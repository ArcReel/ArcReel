import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { LazyBoundary } from "@/components/shared/LazyBoundary";
import { SegmentedControl } from "@/components/ui/segmented-control";
import type { UsageSummary } from "@/types";
import { costEntries } from "@/utils/providers/cost-format";
import { formatUsageAmount } from "../../shared/usage-cost";
import { lazyNamed } from "@/utils/lazy-component";
import { SeriesSwatch } from "./SeriesSwatch";
import { formatCount } from "./usage-record-format";
import type { TrendBucket, TrendMetric } from "./usage-trend";
import { buildTrendBuckets, seriesFor, shortDay } from "./usage-trend";

const UsageTrendChart = lazyNamed(() => import("./UsageTrendChart"), "UsageTrendChart");

const METRICS: { value: TrendMetric; labelKey: string }[] = [
  { value: "calls", labelKey: "usage_trend_metric_calls" },
  { value: "cost", labelKey: "usage_trend_metric_cost" },
];

const NAME_KEYS: Record<TrendMetric, { daily: string; weekly: string }> = {
  calls: { daily: "usage_trend_name_calls_daily", weekly: "usage_trend_name_calls_weekly" },
  cost: { daily: "usage_trend_name_cost_daily", weekly: "usage_trend_name_cost_weekly" },
};

export function UsageTrendCard({ summary }: { summary: UsageSummary | null }) {
  const { t, i18n } = useTranslation("dashboard");
  const [selectedMetric, setMetric] = useState<TrendMetric>("calls");

  const daily = useMemo(() => summary?.daily ?? [], [summary]);
  const { buckets, weekly } = useMemo(() => buildTrendBuckets(daily), [daily]);
  const primary = summary?.primary_currency ?? null;
  const costCurrency = selectedMetric === "cost" ? primary : null;
  const metric = costCurrency ? "cost" : "calls";
  const excluded = costEntries(summary?.kpi.cost).filter(([currency]) => currency !== primary);

  const formatValue = (value: number) =>
    costCurrency ? formatUsageAmount(costCurrency, value) : formatCount(value, i18n.language);

  const bucketLabel = (bucket: TrendBucket) =>
    bucket.days > 1
      ? `${shortDay(bucket.from, i18n.language)} – ${shortDay(bucket.to, i18n.language)} · ${t("usage_trend_merged_days", { count: bucket.days })}`
      : shortDay(bucket.from, i18n.language);

  const name = t(NAME_KEYS[metric][weekly ? "weekly" : "daily"]);

  return (
    <section aria-label={t("usage_trend_title")} className="flex flex-col gap-3 surface-raised ring-1 ring-border/60 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-medium">{t("usage_trend_title")}</h3>
        {weekly && (
          <span className="rounded-full border border-border px-2 py-0.5 text-xs text-muted-foreground">
            {t("usage_trend_weekly_chip")}
          </span>
        )}
        <SegmentedControl
          className="ml-auto"
          label={t("usage_trend_metric_label")}
          value={metric}
          options={METRICS.map(({ value, labelKey }) => ({
            value, label: t(labelKey), disabled: value === "cost" && !primary,
          }))}
          onChange={setMetric}
        />
      </div>

      {buckets.length === 0 ? (
        <p className="py-8 text-center text-sm text-muted-foreground">{t("usage_trend_empty")}</p>
      ) : (
        <div className="h-52">
          <LazyBoundary variant="pane">
            <UsageTrendChart
              buckets={buckets}
              metric={metric}
              name={name}
              formatValue={formatValue}
              bucketLabel={bucketLabel}
            />
          </LazyBoundary>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
        <ul className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
          {seriesFor(metric).map((entry) => (
            <li key={entry.key} className="inline-flex items-center gap-1.5">
              <SeriesSwatch series={entry} />
              {t(entry.labelKey)}
            </li>
          ))}
        </ul>
        {costCurrency && (
          <p className="text-xs text-muted-foreground">
            {excluded.length > 0
              ? t("usage_trend_cost_footnote_excluded", {
                  currency: costCurrency,
                  amounts: excluded.map(([currency, amount]) => formatUsageAmount(currency, amount)).join(" + "),
                })
              : t("usage_trend_cost_footnote", { currency: costCurrency })}
          </p>
        )}
      </div>
    </section>
  );
}
