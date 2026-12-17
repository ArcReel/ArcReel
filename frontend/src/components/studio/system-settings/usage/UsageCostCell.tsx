import { useTranslation } from "react-i18next";

import type { UsageCostParts } from "../../shared/usage-cost";

export function UsageCostCell({ main, others, subscription, unpriced }: UsageCostParts) {
  const { t } = useTranslation("dashboard");
  return (
    <span className="num relative text-right wrap-anywhere">
      {main ?? (subscription || unpriced ? null : "—")}
      {others.map((amount) => <span key={amount} className="block">{amount}</span>)}
      {subscription > 0 && (
        <span className="block text-xs text-muted-foreground">{t("usage_cost_subscription_calls", { count: subscription })}</span>
      )}
      {unpriced > 0 && (
        <span className="block text-xs text-muted-foreground">{t("usage_breakdown_unpriced", { count: unpriced })}</span>
      )}
    </span>
  );
}
