import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { RecordRow } from "./RecordRow";
import { makeUsageRecord } from "./usage-fixtures";
import { usageRecordToView } from "./usage-record-view";

const providerLabel = (provider: string | null) =>
  provider === "google" ? "Google" : (provider ?? "—");

describe("RecordRow", () => {
  it.each([12.8, 0, null] as const)("订阅调用只显示「订阅内」，不显示折算金额（等价估算 %s）", (estimate) => {
    render(
      <table>
        <tbody>
          <RecordRow
            record={usageRecordToView(makeUsageRecord({
              billing_mode: "subscription", cost_amount: null, api_equivalent_cost: estimate, currency: "CNY",
            }))}
            layout="table"
            providerLabel={providerLabel}
          />
        </tbody>
      </table>,
    );
    expect(screen.getByRole("cell", { name: "订阅内" })).toBeInTheDocument();
  });
});
