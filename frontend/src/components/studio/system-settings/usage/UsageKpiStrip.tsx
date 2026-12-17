import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import type { UsageSummary } from "@/types";
import { usageCostParts } from "../../shared/usage-cost";
import { formatCalendarDay, formatCount, formatRatio } from "./usage-record-format";

const DASH = "—";

const RANGE_DAY_OPTIONS: Intl.DateTimeFormatOptions = {
  year: "numeric",
  month: "short",
  day: "numeric",
};

function Cell({ label, value, sub }: { label: string; value: string; sub: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-1 surface-raised ring-1 ring-border/60 p-4 last:bg-primary/[0.06] last:ring-primary/25">
      <dt className="text-xs font-medium text-muted-foreground">{label}</dt>
      <dd className="num wrap-anywhere text-2xl leading-tight font-semibold tracking-tight text-foreground">{value}</dd>
      <dd className="text-xs wrap-anywhere text-muted-foreground">{sub}</dd>
    </div>
  );
}

export function UsageKpiStrip({ summary }: { summary: UsageSummary | null }) {
  const { t, i18n } = useTranslation("dashboard");
  const language = i18n.language;

  const kpi = summary?.kpi;
  const primary = summary?.primary_currency ?? null;
  const cost = kpi ? usageCostParts(kpi, primary) : null;
  const costSub =
    [
      ...(cost?.others.map((amount) => `+ ${amount}`) ?? []),
      ...(cost && cost.subscription > 0 ? [t("usage_cost_subscription_calls", { count: cost.subscription })] : []),
      ...(cost && cost.unpriced > 0 ? [t("usage_kpi_unpriced_count", { count: cost.unpriced })] : []),
    ].join("  ") || DASH;

  return (
    <dl className="grid grid-cols-2 gap-3 @2xl/page:grid-cols-4">
      <Cell
        label={t("usage_kpi_calls")}
        value={kpi ? formatCount(kpi.calls, language) : DASH}
        sub={
          summary?.range
            ? `${formatCalendarDay(summary.range.since, language, RANGE_DAY_OPTIONS)} – ${formatCalendarDay(summary.range.until, language, RANGE_DAY_OPTIONS)}`
            : DASH
        }
      />
      <Cell
        label={t("usage_kpi_success_rate")}
        value={kpi ? formatRatio(kpi.success_rate, language) : DASH}
        sub={kpi ? t("usage_kpi_success_count", { count: kpi.success }) : DASH}
      />
      <Cell
        label={t("usage_kpi_failed")}
        value={kpi ? formatCount(kpi.failed, language) : DASH}
        sub={kpi && kpi.cancelled > 0 ? t("usage_kpi_cancelled_count", { count: kpi.cancelled }) : DASH}
      />
      <Cell
        label={primary ? `${t("usage_kpi_cost")} · ${primary}` : t("usage_kpi_cost")}
        value={cost?.main ?? DASH}
        sub={costSub}
      />
    </dl>
  );
}
