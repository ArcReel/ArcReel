import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "@/i18n";

import { API } from "@/api";
import type { UsageSummary } from "@/types";
import { UsageSubscriptionCard } from "./UsageSubscriptionCard";

const baseSummary: UsageSummary = {
  range: null,
  primary_currency: "USD",
  kpi: {
    calls: 0,
    success: 0,
    failed: 0,
    cancelled: 0,
    success_rate: null,
    cost: {},
    unpriced_calls: 0,
  },
  subscription: {
    calls: 3,
    input_tokens: 12000,
    output_tokens: 4500,
    cache_read_tokens: 3000,
    cache_write_tokens: 500,
    api_equivalent_cost: { USD: 0.1234 },
  },
  daily: [],
  breakdown: {
    project: { rows: [], other: null },
    provider: { rows: [], other: null },
    model: { rows: [], other: null },
  },
  attention: [],
  filter_options: { projects: [], providers: [], models: [] },
};

describe("UsageSubscriptionCard", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("renders subscription tokens, API-equivalent cost note, and account quota windows", async () => {
    vi.spyOn(API, "getAgentLimits").mockResolvedValue({
      accounts: [
        {
          connection_id: 7,
          display_name: "Claude Pro",
          engine_kind: "claude_code",
          account_ref: "claude.ai:org-1:acct-1",
          account_label: "creator@example.com",
          plan_tier: "pro",
          windows: [
            {
              window_id: "five_hour",
              label: "5h Window",
              utilization_percent: 42.5,
              resets_at: "2026-12-06T23:00:00Z",
              status: "ok",
            },
          ],
        },
      ],
    });

    render(<UsageSubscriptionCard summary={baseSummary} />);

    expect(screen.getByTestId("usage-subscription-card")).toBeInTheDocument();
    expect(screen.getByText(/\$0\.1234/)).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByText("Claude Pro")).toBeInTheDocument();
      expect(screen.getByText(/43%/)).toBeInTheDocument();
    });
  });

  it("renders nothing when there are neither subscription calls nor limit accounts", async () => {
    vi.spyOn(API, "getAgentLimits").mockResolvedValue({ accounts: [] });
    const { container } = render(
      <UsageSubscriptionCard
        summary={{
          ...baseSummary,
          subscription: {
            calls: 0,
            input_tokens: 0,
            output_tokens: 0,
            cache_read_tokens: 0,
            cache_write_tokens: 0,
            api_equivalent_cost: {},
          },
        }}
      />,
    );
    await waitFor(() => expect(API.getAgentLimits).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});
