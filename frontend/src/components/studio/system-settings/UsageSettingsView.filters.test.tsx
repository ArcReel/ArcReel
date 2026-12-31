import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import i18n from "@/i18n";
import { useTasksStore } from "@/stores/tasks-store";
import { useUsageRecordsStore } from "@/stores/usage-records-store";
import { makeUsageRecord, makeUsageSummary } from "./usage/usage-fixtures";
import { renderUsageRecordsSection } from "./usage/usage-test-utils";



describe("UsageSettingsView filters", () => {
  beforeEach(() => {
    useUsageRecordsStore.setState(useUsageRecordsStore.getInitialState(), true);
    useTasksStore.setState(useTasksStore.getInitialState(), true);
    vi.restoreAllMocks();
    vi.spyOn(API, "getUsageSummary").mockResolvedValue(makeUsageSummary());
    vi.spyOn(API, "getUsageRecords").mockResolvedValue({
      items: [makeUsageRecord()],
      next_cursor: null,
      total: 1,
    });
  });

  afterEach(async () => {
    vi.useRealTimers();
    await i18n.changeLanguage("zh");
  });

  it("restores the decision filter and requests decision records and totals", async () => {
    renderUsageRecordsSection("section=usage&u_media=decision");
    await waitFor(() => expect(API.getUsageRecords).toHaveBeenCalled());
    expect(screen.getByLabelText("媒体类型")).toHaveTextContent("决策");
    expect(vi.mocked(API.getUsageRecords).mock.calls.at(-1)?.[0]?.mediaTypes).toEqual(["decision"]);
    expect(vi.mocked(API.getUsageSummary).mock.calls.at(-1)?.[0]?.mediaType).toBe("decision");
  });

  it("sends a local-midnight since and the browser time zone in the real request", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date(2026, 2, 15, 8, 30));

    renderUsageRecordsSection();
    await waitFor(() => expect(API.getUsageSummary).toHaveBeenCalled());

    const query = vi.mocked(API.getUsageSummary).mock.calls[0][0];
    expect(query?.since).toBe(new Date(2026, 1, 14, 0, 0, 0, 0).toISOString());
    expect(query?.tz).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone);
  });

  it("drops the previous summary and shows a notice when the next summary request fails", async () => {
    renderUsageRecordsSection();
    await waitFor(() => expect(useUsageRecordsStore.getState().summary).not.toBeNull());
    vi.mocked(API.getUsageSummary).mockRejectedValue(new Error("boom"));

    await userEvent.click(screen.getByRole("button", { name: "7 天" }));

    expect(await screen.findByRole("status")).toHaveTextContent("加载失败");
    expect(useUsageRecordsStore.getState().summary).toBeNull();
  });

  it("returns to the first page when a filter changes", async () => {
    vi.mocked(API.getUsageRecords).mockImplementation(async (query) =>
      query?.statuses?.includes("pending")
        ? { items: [], next_cursor: null, total: 0 }
        : { items: [makeUsageRecord()], next_cursor: query?.cursor ? null : "cursor-2", total: 40 },
    );
    renderUsageRecordsSection();
    await waitFor(() => expect(API.getUsageRecords).toHaveBeenCalled());

    await userEvent.click(screen.getByRole("button", { name: "下一页" }));
    await waitFor(() =>
      expect(
        vi.mocked(API.getUsageRecords).mock.calls.some(([query]) => query?.cursor === "cursor-2"),
      ).toBe(true),
    );
    const seen = vi.mocked(API.getUsageRecords).mock.calls.length;

    await userEvent.click(screen.getByRole("button", { name: "7 天" }));

    await waitFor(() =>
      expect(vi.mocked(API.getUsageRecords).mock.calls.length).toBeGreaterThan(seen),
    );
    for (const [query] of vi.mocked(API.getUsageRecords).mock.calls.slice(seen)) {
      expect(query?.cursor).toBeUndefined();
    }
  });
});
