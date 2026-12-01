import { useTranslation } from "react-i18next";
import { cn } from "cn";

import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import type { ContextUsageSnapshot } from "@/types";

const RING_RADIUS = 7;
const RING_CIRCUMFERENCE = 2 * Math.PI * RING_RADIUS;

export function formatCompactTokens(tokens: number): string {
  const safe = Math.max(0, Math.round(tokens));
  if (safe >= 1_000_000) {
    const millions = safe / 1_000_000;
    const formatted = millions >= 10 ? Math.round(millions).toString() : millions.toFixed(1).replace(/\.0$/, "");
    return `${formatted}M`;
  }
  if (safe >= 1_000) {
    const thousands = safe / 1_000;
    const formatted = thousands >= 100 ? Math.round(thousands).toString() : thousands.toFixed(1).replace(/\.0$/, "");
    return `${formatted}k`;
  }
  return String(safe);
}

export interface ContextUsageIndicatorProps {
  contextUsage: ContextUsageSnapshot | null;
}

export function ContextUsageIndicator({ contextUsage }: ContextUsageIndicatorProps) {
  const { t } = useTranslation("dashboard");

  if (!contextUsage) return null;

  const usedFormatted = formatCompactTokens(contextUsage.used_tokens);
  const hasKnownLimit =
    contextUsage.max_tokens !== null &&
    contextUsage.max_tokens > 0 &&
    contextUsage.percentage !== null &&
    Number.isFinite(contextUsage.percentage);

  if (!hasKnownLimit) {
    return (
      <Tooltip>
        <TooltipTrigger
          render={
            <button
              type="button"
              data-testid="agent-context-usage-unknown-trigger"
              aria-label={t("agent_context_window_aria_unknown", { used: usedFormatted })}
              className="inline-flex h-6 shrink-0 items-center rounded-md px-1.5 text-xs font-medium tabular-nums text-foreground transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            />
          }
        >
          {usedFormatted}
        </TooltipTrigger>
        <TooltipContent side="top" align="end" data-testid="agent-context-usage-tooltip">
          <div className="flex flex-col items-start gap-0.5 py-0.5">
            <span className="font-medium">{t("agent_context_window_title")}</span>
            <span className="tabular-nums">{t("agent_context_window_tokens_only", { used: usedFormatted })}</span>
            <span className="opacity-85">{t("agent_context_window_limit_unknown")}</span>
          </div>
        </TooltipContent>
      </Tooltip>
    );
  }

  const clampedPct = Math.min(100, Math.max(0, contextUsage.percentage!));
  const usedPercent = Math.round(clampedPct);
  const remainingPercent = Math.max(0, 100 - usedPercent);
  const totalFormatted = formatCompactTokens(contextUsage.max_tokens!);
  const dashOffset = RING_CIRCUMFERENCE * (1 - clampedPct / 100);

  const toneClass =
    clampedPct >= 90 ? "text-destructive" : clampedPct >= 70 ? "text-warn" : "text-foreground";

  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <button
            type="button"
            data-testid="agent-context-usage-trigger"
            aria-label={t("agent_context_window_aria", {
              usedPercent,
              used: usedFormatted,
              total: totalFormatted,
            })}
            className="inline-flex size-6 shrink-0 items-center justify-center rounded-md text-foreground transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          />
        }
      >
        <svg
          viewBox="0 0 20 20"
          className="size-4"
          aria-hidden="true"
          data-testid="agent-context-usage-ring"
        >
          <circle
            cx="10"
            cy="10"
            r={RING_RADIUS}
            fill="none"
            stroke="currentColor"
            strokeWidth="2.25"
            className="opacity-25"
          />
          <circle
            cx="10"
            cy="10"
            r={RING_RADIUS}
            fill="none"
            stroke="currentColor"
            strokeWidth="2.25"
            strokeLinecap="round"
            strokeDasharray={RING_CIRCUMFERENCE}
            strokeDashoffset={dashOffset}
            transform="rotate(-90 10 10)"
            className={cn("transition-all duration-fast", toneClass)}
          />
        </svg>
      </TooltipTrigger>
      <TooltipContent side="top" align="end" data-testid="agent-context-usage-tooltip">
        <div className="flex flex-col items-start gap-0.5 py-0.5">
          <span className="font-medium">{t("agent_context_window_title")}</span>
          <span className="tabular-nums">
            {t("agent_context_window_percent_summary", { usedPercent, remainingPercent })}
          </span>
          <span className="tabular-nums opacity-85">
            {t("agent_context_window_tokens_summary", { used: usedFormatted, total: totalFormatted })}
          </span>
        </div>
      </TooltipContent>
    </Tooltip>
  );
}
