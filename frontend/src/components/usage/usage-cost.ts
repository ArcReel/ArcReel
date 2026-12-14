import { costEntries, formatCurrencyAmount } from "@/utils/providers/cost-format";

/** 汇总金额保留服务端的 6 位小数精度，避免把小额按两位显示成 0。 */
export function formatUsageAmount(currency: string, amount: number): string {
  return formatCurrencyAmount(currency, amount, { maximumFractionDigits: 6 });
}

interface CostStats {
  calls: number;
  cost: Record<string, number>;
  subscription_calls?: number;
  unpriced_calls: number;
}

export interface UsageCostParts {
  /** 主币种（或唯一币种）的金额；没有按量计价的调用时为 null，界面显示破折号而不是 0。 */
  main: string | null;
  /** 其他币种分别列出，不换算相加。 */
  others: string[];
  subscription: number;
  unpriced: number;
}

/**
 * 一组调用的费用读法（ADR 0016）：只把按 API 价格算出的按量金额计入金额；订阅内与价格未知单独计数，
 * 不当作 0。按量调用都算出 0 时才显示 0。
 */
export function usageCostParts(stats: CostStats, primary: string | null): UsageCostParts {
  const entries = costEntries(stats.cost);
  const ordered = [...entries.filter(([currency]) => currency === primary), ...entries.filter(([currency]) => currency !== primary)];
  const subscription = stats.subscription_calls ?? 0;
  const unpriced = stats.unpriced_calls;
  const [first, ...rest] = ordered.map(([currency, amount]) => formatUsageAmount(currency, amount));
  const pricedMetered = stats.calls - subscription - unpriced;
  const zero = pricedMetered > 0 ? (primary ? formatUsageAmount(primary, 0) : "0") : null;
  return { main: first ?? zero, others: rest, subscription, unpriced };
}
