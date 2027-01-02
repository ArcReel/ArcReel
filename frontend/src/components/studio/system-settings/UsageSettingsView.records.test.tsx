import { seedTaskState } from "@/test/task-state";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { API } from "@/api";
import type { UsageRecordsQuery } from "@/api";
import { useTasksStore } from "@/stores/tasks-store";
import { useUsageRecordsStore } from "@/stores/usage-records-store";
import { createDeferred } from "@/test/deferred";
import { makeTask } from "@/test/factories";
import type { EpisodeItemRef, UsageRecordPage } from "@/types";
import { makeUsageAgentSession, makeUsageRecord, makeUsageSummary } from "./usage/usage-fixtures";
import { renderUsageRecordsSection } from "./usage/usage-test-utils";

const EMPTY_PAGE: UsageRecordPage = { items: [], next_cursor: null, total: 0 };

function itemRef(itemId: string, position: number): EpisodeItemRef {
  return {
    episode_title: "",
    episode_position: 1,
    item_id: itemId,
    item_position: position,
    item_excerpt: "",
    item_thumbnail: null,
  };
}

async function rowOfItem(label: string): Promise<HTMLTableRowElement> {
  return (await screen.findByRole("img", { name: label })).closest("tr") as HTMLTableRowElement;
}

function isPendingQuery(query: UsageRecordsQuery | undefined): boolean {
  return query?.since === undefined;
}

describe("UsageSettingsView records", () => {
  let recordsPage: UsageRecordPage;
  let pendingPage: UsageRecordPage;

  beforeEach(() => {
    useUsageRecordsStore.setState(useUsageRecordsStore.getInitialState(), true);
    useTasksStore.setState(useTasksStore.getInitialState(), true);
    vi.restoreAllMocks();
    useTasksStore.getState().setRefreshScope({ projectName: null });
    vi.spyOn(API, "getUsageSummary").mockResolvedValue(makeUsageSummary());
    recordsPage = EMPTY_PAGE;
    pendingPage = EMPTY_PAGE;
    vi.spyOn(API, "getUsageRecords").mockImplementation(async (query) =>
      isPendingQuery(query) ? pendingPage : recordsPage,
    );
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it.each(["section=usage", "section=usage&u_view=agent"])(
    "waits for the first response before showing empty usage for %s",
    async (search) => {
      const { applyFilters } = useUsageRecordsStore.getState();
      const start = createDeferred<void>();
      useUsageRecordsStore.setState({
        applyFilters: async (...args) => {
          await start.promise;
          await applyFilters(...args);
        },
      });
      vi.spyOn(API, "getUsageSessions").mockResolvedValue({ items: [], next_cursor: null, total: 0 });
      renderUsageRecordsSection(search);
      expect(screen.getByRole("status")).toHaveTextContent("加载中");
      expect(screen.queryByText(/这段时间还没有|还没有使用记录/)).not.toBeInTheDocument();

      start.resolve();
      expect(await screen.findByText("这段时间还没有调用。")).toBeInTheDocument();
      expect(await screen.findByText(search.includes("agent") ? /还没有 Agent 会话/ : /还没有使用记录/)).toBeInTheDocument();
    },
  );

  it("retries expanded session details on refresh even when the latest call time is unchanged", async () => {
    const session = makeUsageAgentSession();
    vi.spyOn(API, "getUsageSessions").mockResolvedValue({ items: [session], next_cursor: null, total: 1 });
    vi.spyOn(API, "getUsageSession")
      .mockRejectedValueOnce(new Error("unavailable"))
      .mockResolvedValue({ session_id: session.session_id, items: [] });
    renderUsageRecordsSection("section=usage&u_view=agent");
    await userEvent.click(await screen.findByRole("button", { name: /展开.*分镜讨论/ }));
    expect(await screen.findByText(/明细加载失败/)).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "刷新" }));
    expect(await screen.findByRole("table", { name: /分镜讨论/ })).toBeVisible();
  });

  it("keeps each currency, including explicit zero, separate from subscription usage in a session", async () => {
    vi.spyOn(API, "getUsageSessions").mockResolvedValue({
      items: [makeUsageAgentSession({
        calls: 3, cost: { CNY: 0, USD: 0.000012 }, subscription_calls: 1, api_equivalent_cost: { CNY: 12.8 },
      })],
      next_cursor: null,
      total: 1,
    });
    renderUsageRecordsSection("section=usage&u_view=agent");

    const row = await screen.findByRole("row", { name: /分镜讨论/ });
    expect(row).toHaveTextContent("CN¥0.00");
    expect(row).toHaveTextContent("$0.000012");
    expect(row).toHaveTextContent("订阅内 1 次");
    expect(row).not.toHaveTextContent("12.80");
  });

  it("labels global generation records as global library usage", async () => {
    recordsPage = {
      items: [makeUsageRecord({ project_name: null, scope_kind: "global", purpose: "free_generation" })],
      next_cursor: null,
      total: 1,
    };
    renderUsageRecordsSection();
    expect(await screen.findByRole("row", { name: /全局素材库/ })).toBeInTheDocument();
  });

  it("distinguishes missing prices, zero cost and small charges", async () => {
    recordsPage = {
      items: [
        makeUsageRecord({
          id: 1,
          segment_id: "E1S01",
          segment_ref: itemRef("S01", 4),
          cost_amount: null,
          unpriced_reason: "missing_rate",
        }),
        makeUsageRecord({ id: 2, segment_id: "E1S02", segment_ref: itemRef("S02", 5), cost_amount: 0 }),
        makeUsageRecord({ id: 3, segment_id: "E1S03", segment_ref: itemRef("S03", 6), cost_amount: 0.000012 }),
      ],
      next_cursor: null,
      total: 3,
    };
    renderUsageRecordsSection();

    const unpriced = within(await rowOfItem("分镜 4"));
    const free = within(await rowOfItem("分镜 5"));
    const paid = within(await rowOfItem("分镜 6"));
    expect(unpriced.getByText("未定价")).toBeInTheDocument();
    expect(free.queryByText("未定价")).not.toBeInTheDocument();
    expect(free.getByText("$0.00")).toBeInTheDocument();
    expect(paid.getByText("$0.000012")).toBeInTheDocument();
  });

  it("keeps the requested page when a download resumes during pagination", async () => {
    const failed = makeUsageRecord({
      task_id: "t-retry",
      status: "failed",
      error_code: "download_failed",
      segment_ref: itemRef("S06", 6),
    });
    recordsPage = { items: [failed], next_cursor: "cursor-2", total: 73 };
    const nextPage = createDeferred<UsageRecordPage>();
    vi.mocked(API.getUsageRecords).mockImplementation(async (query) => {
      if (query?.cursor === "cursor-2") return nextPage.promise;
      return isPendingQuery(query) ? pendingPage : recordsPage;
    });
    renderUsageRecordsSection();
    expect(await screen.findByText("下载失败")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "下一页" }));
    act(() => seedTaskState({
      tasks: [makeTask({ task_id: "t-retry", status: "running", media_type: "video" })],
    }));
    await act(async () => nextPage.resolve({
      items: [makeUsageRecord({ segment_ref: itemRef("S12", 12) })],
      next_cursor: null,
      total: 73,
    }));

    expect(await screen.findByText("21～21 / 73")).toBeInTheDocument();
    expect(await rowOfItem("分镜 12")).toBeInTheDocument();
  });

  it("shows a task-less pending call only once when filtering to in-progress", async () => {
    const pending = makeUsageRecord({
      id: 99,
      status: "pending",
      segment_id: null,
      purpose: "script_generation",
    });
    pendingPage = { items: [pending], next_cursor: null, total: 1 };
    recordsPage = { items: [pending], next_cursor: null, total: 1 };

    renderUsageRecordsSection("section=usage&u_status=pending");

    expect(await screen.findAllByText("剧本生成")).toHaveLength(1);
    expect(screen.queryByText(/1～0 \/ 1/)).not.toBeInTheDocument();
  });

  it("keeps pending rows and retries after a failed poll without refreshing the whole page", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const pending = makeUsageRecord({ status: "pending", segment_id: null, purpose: "script_generation" });
    pendingPage = { items: [pending], next_cursor: null, total: 1 };
    renderUsageRecordsSection();
    expect(await screen.findByText("剧本生成")).toBeVisible();
    vi.mocked(API.getUsageRecords).mockRejectedValueOnce(new Error("offline"));
    vi.mocked(API.getUsageSummary).mockClear();
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(screen.getByText("进行中的调用记录刷新失败，列表可能不是最新的。")).toBeVisible();
    expect(screen.getByText("剧本生成")).toBeVisible();
    expect(API.getUsageSummary).not.toHaveBeenCalled();
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(screen.queryByText("进行中的调用记录刷新失败，列表可能不是最新的。")).not.toBeInTheDocument();
    expect(screen.getByText("剧本生成")).toBeVisible();
  });

  it("keeps the pending poll on schedule while more in-progress rows arrive", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    seedTaskState({
      tasks: [makeTask({ task_id: "t-a", status: "running", resource_id: "E1S01" })],
    });
    renderUsageRecordsSection();
    await waitFor(() => expect(API.getUsageRecords).toHaveBeenCalled());
    const busy = vi.mocked(API.getUsageRecords).mock.calls.length;

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    await act(async () => {
      seedTaskState({
        tasks: [
          makeTask({ task_id: "t-a", status: "running", resource_id: "E1S01" }),
          makeTask({ task_id: "t-b", status: "queued", resource_id: "E1S02" }),
        ],
      });
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });

    expect(vi.mocked(API.getUsageRecords).mock.calls.length).toBe(busy + 1);
  });

  it("coalesces overlapping pending polls into one follow-up request", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const first = createDeferred<UsageRecordPage>();
    const second = createDeferred<UsageRecordPage>();
    let pendingCalls = 0;
    vi.mocked(API.getUsageRecords).mockImplementation((query) => {
      if (!isPendingQuery(query)) return Promise.resolve(EMPTY_PAGE);
      pendingCalls += 1;
      return pendingCalls === 1 ? first.promise : second.promise;
    });
    seedTaskState({
      tasks: [makeTask({ task_id: "t-poll", status: "running", resource_id: "E1S03" })],
    });

    renderUsageRecordsSection();
    await waitFor(() => expect(pendingCalls).toBe(1));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(9000);
    });
    expect(pendingCalls).toBe(1);

    first.resolve(EMPTY_PAGE);
    await waitFor(() => expect(pendingCalls).toBe(2));
    second.resolve(EMPTY_PAGE);
  });
});
