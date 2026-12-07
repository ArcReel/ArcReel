import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "@/i18n";

import { createDeferred } from "@/test/deferred";
import { formatDate } from "@/utils/date-format";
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
      expect(screen.getByText("Claude Pro")).toHaveClass("truncate");
      expect(screen.getByText("5 小时额度")).toBeInTheDocument();
      const time = formatDate("2026-12-06T23:00:00Z", "zh", { dateStyle: "short", timeStyle: "short" });
      expect(screen.getByText(`重置时间：${time}`)).toBeInTheDocument();
      expect(screen.getByText(/43%/)).toBeInTheDocument();
    });
  });

  it("aborts an older quota request on refresh and keeps the latest localized window", async () => {
    const first = createDeferred<Awaited<ReturnType<typeof API.getAgentLimits>>>();
    const getLimits = vi.spyOn(API, "getAgentLimits").mockReturnValueOnce(first.promise).mockResolvedValue({
      accounts: [{
        connection_id: 1, display_name: "Current", engine_kind: "claude_code", account_ref: null,
        plan_tier: null, account_label: null,
        windows: ["weekly", "session", "experimental"].map((window_id) => ({
          window_id, label: window_id, utilization_percent: 13, resets_at: null, status: "ok",
        })),
      }],
    });
    const { rerender } = render(<UsageSubscriptionCard summary={baseSummary} />);
    rerender(<UsageSubscriptionCard summary={{ ...baseSummary }} />);
    expect(getLimits.mock.calls[0][0]?.signal?.aborted).toBe(true);
    await screen.findByText("每周额度");
    await act(async () => first.resolve({ accounts: [] }));
    expect(screen.getByText("会话额度")).toBeInTheDocument();
    expect(screen.getByText("其他额度")).toBeInTheDocument();
    expect(screen.queryByText(/重置时间/)).not.toBeInTheDocument();
  });

  it("marks retained quotas after a failed refresh and clears the warning on success", async () => {
    const account = {
      connection_id: 1, display_name: "Quota account", engine_kind: "claude_code",
      plan_tier: null, account_label: null, account_ref: null, windows: [],
    };
    vi.spyOn(API, "getAgentLimits")
      .mockResolvedValueOnce({ accounts: [account] })
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ accounts: [{ ...account, display_name: "Updated account" }] });
    const { rerender } = render(<UsageSubscriptionCard summary={baseSummary} />);
    await screen.findByText("Quota account");
    rerender(<UsageSubscriptionCard summary={{ ...baseSummary }} />);
    expect(await screen.findByRole("status")).toHaveTextContent("额度刷新失败");
    expect(screen.getByText("Quota account")).toBeVisible();
    rerender(<UsageSubscriptionCard summary={{ ...baseSummary }} />);
    expect(await screen.findByText("Updated account")).toBeVisible();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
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
