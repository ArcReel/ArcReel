import { useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { SeriesSwatch } from "./SeriesSwatch";
import { UsageCostCell } from "./UsageCostCell";
import { formatRatio } from "./usage-record-format";
import type { TrendBucket, TrendMetric, TrendSeries } from "./usage-trend";
import { bucketCalls, bucketSuccessRate, bucketTotal, seriesFor, shortDay, trendTicks } from "./usage-trend";

const MAX_BAR_WIDTH = 24;
const BAR_RADIUS = 4;

export interface UsageTrendChartProps {
  buckets: TrendBucket[];
  metric: TrendMetric;
  name: string;
  formatValue: (value: number) => string;
  bucketLabel: (bucket: TrendBucket) => string;
}

function TrendTotal({ bucket, metric, formatValue }: {
  bucket: TrendBucket;
  metric: TrendMetric;
  formatValue: (value: number) => string;
}) {
  const total = bucketTotal(metric, bucket);
  const main = total === undefined ? null : formatValue(total);
  if (metric === "calls") return <span className="num">{main}</span>;
  return (
    <UsageCostCell
      main={main}
      others={[]}
      subscription={bucket.subscription}
      unpriced={bucket.unpriced}
    />
  );
}

function TrendTooltip({
  bucket,
  metric,
  series,
  formatValue,
  bucketLabel,
}: {
  bucket: TrendBucket;
  metric: TrendMetric;
  series: readonly TrendSeries[];
  formatValue: (value: number) => string;
  bucketLabel: (bucket: TrendBucket) => string;
}) {
  const { t, i18n } = useTranslation("dashboard");
  return (
    <div className="flex w-48 flex-col gap-1 glass-surface rounded-xl px-2.5 py-2 text-xs text-popover-foreground shadow-overlay ring-1 ring-foreground/10">
      <div className="text-muted-foreground">{bucketLabel(bucket)}</div>
      <ul className="flex flex-col gap-0.5">
        {series.map((entry) => {
          const value = entry.value(bucket);
          if (value === undefined) return null;
          return (
            <li key={entry.key} className="flex items-center gap-2">
              <SeriesSwatch series={entry} />
              <span className="text-subtle-foreground">{t(entry.labelKey)}</span>
              <span className="num ml-auto">{formatValue(value)}</span>
            </li>
          );
        })}
      </ul>
      <div className="flex items-center justify-between border-t border-border pt-1">
        <span className="text-subtle-foreground">{t("usage_trend_total")}</span>
        <TrendTotal bucket={bucket} metric={metric} formatValue={formatValue} />
      </div>
      {metric === "cost" && (
        <div className="flex items-center justify-between text-muted-foreground">
          <span>{t("usage_kpi_calls")}</span>
          <span className="num">{bucketCalls(bucket)}</span>
        </div>
      )}
      {metric === "calls" && (
        <div className="flex items-center justify-between text-muted-foreground">
          <span>{t("usage_kpi_success_rate")}</span>
          <span className="num">{formatRatio(bucketSuccessRate(bucket), i18n.language)}</span>
        </div>
      )}
    </div>
  );
}

export function UsageTrendChart({ buckets, metric, name, formatValue, bucketLabel }: UsageTrendChartProps) {
  const { t, i18n } = useTranslation("dashboard");
  const series = seriesFor(metric);

  const plot = useRef<SVGSVGElement>(null);
  const [size, setSize] = useState({ width: 320, height: 208 });
  const [hover, setHover] = useState<number>();
  useLayoutEffect(() => {
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      setSize({ width, height });
    });
    observer.observe(plot.current!);
    return () => observer.disconnect();
  }, []);

  const ticks = trendTicks(metric, Math.max(0, ...buckets.map(bucket => bucketTotal(metric, bucket) ?? 0)));
  const left = metric === "cost" ? 90 : 56;
  const bottom = size.height - 30;
  const step = Math.max(0, size.width - left - 4) / buckets.length;
  const width = Math.min(MAX_BAR_WIDTH, step * .8);
  const y = (value: number) => bottom - value / ticks[ticks.length - 1] * (bottom - 8);
  const center = (index: number) => left + step * (index + .5);
  // Keep the final date and the original 16px tick gap, including after web fonts load.
  const dates = useRef<SVGGElement>(null);
  useLayoutEffect(() => {
    const labels = Array.from(dates.current!.querySelectorAll("text"));
    function place() {
      const widths = labels.map(label => label.getComputedTextLength());
      let limit = size.width - 4;
      for (let i = labels.length - 1; i >= 0; i--) {
        const half = widths[i] / 2;
        const x = Math.min(left + step * (i + .5), size.width - 4 - half);
        const fits = x + half <= limit && x - half >= left;
        labels[i].style.visibility = fits ? "visible" : "hidden";
        labels[i].setAttribute("x", String(x));
        if (fits) limit = x - half - 16;
      }
    }
    if (!document.fonts) return;
    let active = true;
    place();
    void document.fonts.ready.then(() => { if (active) place(); });
    return () => { active = false; };
  }, [size.width, left, step, buckets, i18n.language]);

  return (
    <div>
      <div role="img" aria-label={name} className="relative h-52 text-xs" data-slot="chart">
        <svg ref={plot} className="size-full fill-muted-foreground" onPointerLeave={() => setHover(undefined)}
          onPointerCancel={() => setHover(undefined)} onPointerUp={e => { if (e.pointerType === "touch") setHover(undefined); }}>
          {ticks.map(tick => (
            <g key={tick}>
              <line x1={left} x2={size.width - 4} y1={y(tick)} y2={y(tick)} stroke="var(--border)" strokeDasharray="3 4" />
              <text x={left - 8} y={y(tick)} textAnchor="end" dy=".355em">{formatValue(tick)}</text>
            </g>
          ))}
          {buckets.map((bucket, i) => {
            const x = center(i);
            let total = 0;
            return (
              <g key={bucket.from} onPointerEnter={() => setHover(i)} onPointerLeave={() => setHover(undefined)}>
                {series.map((entry, index) => {
                  const base = y(total);
                  total += entry.value(bucket) ?? 0;
                  const top = y(total);
                  if (base <= top) return null;
                  const radius = index === series.length - 1 ? Math.min(BAR_RADIUS, width / 2, (base - top) / 2) : 0;
                  const start = x - width / 2;
                  if (!radius) return <rect key={entry.key} fill={entry.color} x={start} y={top} width={width} height={base - top} />;
                  const arc = `a${radius},${radius} 0 0 1 ${radius}`;
                  return <path key={entry.key} fill={entry.color}
                    d={`M${start} ${base}V${top + radius}${arc} ${-radius}h${width - 2 * radius}${arc} ${radius}V${base}Z`} />;
                })}
                <rect x={x - step / 2} y={8} width={step} height={Math.max(0, bottom - 8)} fill="transparent" />
              </g>
            );
          })}
          <g ref={dates} textAnchor="middle">
            {buckets.map(bucket => (
              <text key={bucket.from} y={bottom + 8} dy=".71em">{shortDay(bucket.from, i18n.language)}</text>
            ))}
          </g>
        </svg>
        {hover !== undefined && buckets[hover] && (
          <div role="tooltip" className="pointer-events-none absolute top-2 z-10"
            style={center(hover) > size.width / 2
              ? { right: `clamp(0px, ${size.width - center(hover) + width / 2 + 10}px, 100% - 12rem)` }
              : { left: `clamp(0px, ${center(hover) + width / 2 + 10}px, 100% - 12rem)` }}>
            <TrendTooltip bucket={buckets[hover]} {...{ metric, series, formatValue, bucketLabel }} />
          </div>
        )}
      </div>

      <table className="sr-only">
        <caption>{name}</caption>
        <thead>
          <tr>
            <th scope="col">{t("usage_trend_col_bucket")}</th>
            {series.map((entry) => (
              <th key={entry.key} scope="col">
                {t(entry.labelKey)}
              </th>
            ))}
            <th scope="col">{t("usage_trend_total")}</th>
          </tr>
        </thead>
        <tbody>
          {buckets.map((bucket) => (
            <tr key={bucket.from}>
              <th scope="row">{bucketLabel(bucket)}</th>
              {series.map((entry) => {
                const value = entry.value(bucket);
                return <td key={entry.key}>{value === undefined ? "—" : formatValue(value)}</td>;
              })}
              <td><TrendTotal bucket={bucket} metric={metric} formatValue={formatValue} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
