import { useEffect, useState } from "react";
import { Gauge } from "lucide-react";
import { useTranslation } from "react-i18next";

import { API } from "@/api";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { formatDate } from "@/utils/date-format";
import type { UsageSummary } from "@/types";
import type { ConnectionLimitsEntry } from "@/types/agent/agent-connection";
import { costEntries, formatCurrencyAmount } from "@/utils/providers/cost-format";
import { formatTokenAmount } from "./usage-record-format";

const windowLabels = new Map([
  ["overage", "usage_limit_overage"],
  ["session", "usage_limit_session"],
  ["five_hour", "usage_limit_five_hour"],
  ["weekly", "usage_limit_weekly"],
  ["seven_day", "usage_limit_weekly"],
  ["seven_day_opus", "usage_limit_weekly_opus"],
  ["seven_day_sonnet", "usage_limit_weekly_sonnet"],
]);

function resetTime(value: string, language: string) {
  const date = /^\d{10}$/.test(value) ? new Date(Number(value) * 1000) : value;
  return formatDate(date, language, { dateStyle: "short", timeStyle: "short" });
}

interface UsageSubscriptionCardProps {
  summary: UsageSummary | null;
}

export function UsageSubscriptionCard({ summary }: UsageSubscriptionCardProps) {
  const { t, i18n } = useTranslation("dashboard");
  const [accounts, setAccounts] = useState<ConnectionLimitsEntry[]>([]);

  const [refreshFailed, setRefreshFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    API.getAgentLimits({ signal: controller.signal })
      .then((res) => {
        if (controller.signal.aborted) return;
        setAccounts(res.accounts ?? []);
        setRefreshFailed(false);
      })
      .catch(() => {
        if (!controller.signal.aborted) setRefreshFailed(true);
      });
    return () => controller.abort();
  }, [summary]);

  const sub = summary?.subscription;
  const hasSubscriptionCalls = Boolean(sub && sub.calls > 0);
  const hasLimitAccounts = accounts.length > 0;
  if (!hasSubscriptionCalls && !hasLimitAccounts) return null;

  const equivEntries = sub ? costEntries(sub.api_equivalent_cost) : [];
  const equivText =
    equivEntries.length > 0
      ? equivEntries
          .map(([currency, amount]) => formatCurrencyAmount(currency, amount, { maximumFractionDigits: 4 }))
          .join(" + ")
      : "—";

  return (
    <section
      aria-label={t("usage_subscription_plane_title")}
      data-testid="usage-subscription-card"
      className="flex flex-col gap-3 rounded-xl border border-border bg-card p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Gauge className="size-4 text-primary" aria-hidden />
          <h3 className="text-sm font-medium">{t("usage_subscription_plane_title")}</h3>
        </div>
        <span className="text-xs text-muted-foreground">{t("usage_subscription_excluded_note")}</span>
      </div>

      {sub && sub.calls > 0 && (
        <div className="flex flex-col gap-2">
          <dl className="grid grid-cols-2 gap-3 text-xs @2xl/page:grid-cols-4">
            <div className="flex flex-col gap-0.5">
              <dt className="text-muted-foreground">{t("usage_subscription_input_tokens")}</dt>
              <dd className="num text-base font-medium text-foreground">
                {formatTokenAmount(sub.input_tokens, i18n.language, t)}
              </dd>
            </div>
            <div className="flex flex-col gap-0.5">
              <dt className="text-muted-foreground">{t("usage_subscription_output_tokens")}</dt>
              <dd className="num text-base font-medium text-foreground">
                {formatTokenAmount(sub.output_tokens, i18n.language, t)}
              </dd>
            </div>
            <div className="flex flex-col gap-0.5">
              <dt className="text-muted-foreground">{t("usage_subscription_cache_tokens")}</dt>
              <dd className="num text-base font-medium text-foreground">
                {formatTokenAmount(sub.cache_read_tokens + sub.cache_write_tokens, i18n.language, t)}
              </dd>
            </div>
            <div className="flex flex-col gap-0.5">
              <dt className="text-muted-foreground">{t("usage_subscription_api_equivalent")}</dt>
              <dd className="num text-base font-medium text-muted-foreground">{equivText}</dd>
            </div>
          </dl>
          {(sub.media_calls ?? 0) > 0 && (
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
              <span>{t("usage_subscription_calls_text", { count: sub.text_calls ?? 0 })}</span>
              {(sub.image_calls ?? 0) > 0 && (
                <span>{t("usage_subscription_calls_image", { count: sub.image_calls ?? 0 })}</span>
              )}
              {(sub.video_calls ?? 0) > 0 && (
                <span>{t("usage_subscription_calls_video", { count: sub.video_calls ?? 0 })}</span>
              )}
              {(sub.audio_calls ?? 0) > 0 && (
                <span>{t("usage_subscription_calls_audio", { count: sub.audio_calls ?? 0 })}</span>
              )}
            </div>
          )}
          {equivEntries.length > 0 && (
            <p className="text-xs text-muted-foreground">{t("usage_subscription_equivalent_disclaimer")}</p>
          )}
        </div>
      )}

      {refreshFailed && (
        <p role="status" className="text-xs text-warn">{t("usage_subscription_limits_refresh_failed")}</p>
      )}
      {accounts.length > 0 && (
        <div className="flex flex-col gap-2 border-t border-border pt-3">
          <span className="text-xs font-medium text-muted-foreground">{t("usage_subscription_limits_title")}</span>
          <div className="grid grid-cols-1 gap-2 @md/page:grid-cols-2">
            {accounts.map((acc) => (
              <div key={acc.connection_id} className="flex flex-col gap-1.5 rounded-lg border border-border bg-muted/30 p-3 text-xs">
                <div className="flex min-w-0 items-center justify-between gap-2">
                  <TruncatedText className="font-medium text-foreground" text={acc.display_name} />
                  {acc.plan_tier && (
                    <span className="rounded bg-muted px-1.5 py-0.5 text-xs text-muted-foreground">
                      {acc.plan_tier}
                    </span>
                  )}
                </div>
                {acc.windows.length === 0 ? (
                  <p className="text-muted-foreground">{t("usage_subscription_limits_pending")}</p>
                ) : (
                  <ul className="flex flex-col gap-1.5">
                    {acc.windows.map((win) => (
                      <li key={win.window_id} className="flex flex-col gap-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-muted-foreground">{t(windowLabels.get(win.window_id) ?? "usage_limit_other")}</span>
                          <span className="num text-foreground">
                            {win.utilization_percent != null ? `${Math.round(win.utilization_percent)}%` : "—"}
                          </span>
                        </div>
                        {win.resets_at && (
                          <span className="text-xs text-muted-foreground">
                            {t("usage_subscription_resets_at", { time: resetTime(win.resets_at, i18n.language) })}
                          </span>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
