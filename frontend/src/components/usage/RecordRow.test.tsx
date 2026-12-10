import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { RecordRow } from "./RecordRow";
import { makeUsageRecord } from "./usage-fixtures";
import { usageRecordToView } from "./usage-record-view";

const providerLabel = (provider: string | null) =>
  provider === "google" ? "Google" : (provider ?? "—");

describe("RecordRow", () => {
  it.each([
    [12.8, /^套餐包含\s*约 CN¥12\.80$/],
    [0, /^套餐包含\s*约 CN¥0\.00$/],
    [null, "套餐包含"],
  ] as const)("shows the subscription cost cell for a %s estimate", (estimate, name) => {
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
    expect(screen.getByRole("cell", { name })).toBeInTheDocument();
  });
});
