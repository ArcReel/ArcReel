import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";

import { UsageTrendCard } from "./UsageTrendCard";
import { makeUsageDaily, makeUsageSummary } from "./usage-fixtures";

it("keeps missing primary amounts distinct from zero when merging weeks", async () => {
  const daily = makeUsageDaily(91, "2026-03-01", (day) => {
    if (day === 0) return { success: 1, subscription_calls: 1 };
    if (day === 1) return { success: 1, unpriced_calls: 1 };
    if (day === 7) return { success: 1, cost_by_media_type: { image: 0 } };
    if (day === 14) return { success: 1, cost_by_media_type: { video: 0.000012 } };
    if (day === 21) return { success: 1 }; // 仅有其他币种的调用。
    return {};
  });

  const summary = makeUsageSummary({ daily, primary_currency: "USD" });
  render(<UsageTrendCard summary={summary} />);
  await userEvent.click(screen.getByRole("button", { name: "参考费用" }));

  const missing = await screen.findByRole("row", { name: /3\/1 – 3\/7/ });
  expect(missing).toHaveTextContent("订阅内 1 次");
  expect(missing).toHaveTextContent("1 次未定价");
  expect(missing).not.toHaveTextContent("$");
  expect(screen.getByRole("row", { name: /3\/8 – 3\/14/ })).toHaveTextContent("$0.00");
  expect(screen.getByRole("row", { name: /3\/15 – 3\/21/ })).toHaveTextContent("$0.000012");
  expect(screen.getByRole("row", { name: /3\/22 – 3\/28/ })).not.toHaveTextContent("$");
});
