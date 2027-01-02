import { CALL_TYPES as MEDIA_TYPES } from "@/types/providers/provider";
import { create } from "zustand";

import { API } from "@/api";
import { isAbortError } from "@/utils/async";
import type { UsageRecordsQuery, UsageSessionsQuery, UsageSummaryQuery } from "@/api";
import type {
  CallType,
  UsageAgentSession,
  UsageRecord,
  UsageRecordDetail,
  UsageScopeKind,
  UsageSummary,
  UsageView,
} from "@/types";

export type UsageTimeRange = "7d" | "30d" | "90d" | "all";

export type UsageStatusFilter =
  | "all"
  | "pending"
  | "success"
  | "failed"
  | "cancelled";

export interface UsageRecordsFilters {
  view: UsageView;
  range: UsageTimeRange;
  project: string | null;
  scopeKind: UsageScopeKind | null;
  provider: string | null;
  model: string | null;
  mediaType: CallType | null;
  segment: string | null;
  status: UsageStatusFilter;
}

export const USAGE_PAGE_SIZE = 20;

export const DEFAULT_USAGE_FILTERS: UsageRecordsFilters = {
  view: "generation",
  range: "30d",
  project: null,
  scopeKind: null,
  provider: null,
  model: null,
  mediaType: null,
  segment: null,
  status: "all",
};

export function viewPatch(view: UsageView): Partial<UsageRecordsFilters> {
  return { view, scopeKind: null, provider: null, model: null, mediaType: null, segment: null, status: "all" };
}

const RANGE_DAYS: Record<Exclude<UsageTimeRange, "all">, number> = {
  "7d": 7,
  "30d": 30,
  "90d": 90,
};

const STATUS_FILTERS: readonly UsageStatusFilter[] = [
  "all",
  "pending",
  "success",
  "failed",
  "cancelled",
];

const QUERY_PREFIX = "u_";

const SCOPE_KINDS: readonly UsageScopeKind[] = ["project", "global", "endpoint_trial"];

function isRange(value: string | null): value is UsageTimeRange {
  return value === "7d" || value === "30d" || value === "90d" || value === "all";
}

export function parseUsageFilters(search: string): UsageRecordsFilters {
  const params = new URLSearchParams(search);
  const get = (key: string) => params.get(`${QUERY_PREFIX}${key}`);
  const range = get("range");
  const mediaType = get("media");
  const status = get("status");
  const project = get("project");
  const scopeKind = SCOPE_KINDS.find((value) => value === get("scope")) ?? null;
  return {
    view: get("view") === "agent" ? "agent" : DEFAULT_USAGE_FILTERS.view,
    range: isRange(range) ? range : DEFAULT_USAGE_FILTERS.range,
    project,
    scopeKind: project === null ? scopeKind : null,
    provider: get("provider"),
    model: get("model"),
    mediaType: MEDIA_TYPES.find((type) => type === mediaType) ?? null,
    segment: get("segment"),
    status:
      STATUS_FILTERS.find((value) => value === status) ??
      DEFAULT_USAGE_FILTERS.status,
  };
}

export function writeUsageFilters(
  params: URLSearchParams,
  filters: UsageRecordsFilters,
): URLSearchParams {
  const set = (key: string, value: string | null) => {
    if (value === null) params.delete(`${QUERY_PREFIX}${key}`);
    else params.set(`${QUERY_PREFIX}${key}`, value);
  };
  set("view", filters.view === DEFAULT_USAGE_FILTERS.view ? null : filters.view);
  set("range", filters.range === DEFAULT_USAGE_FILTERS.range ? null : filters.range);
  set("project", filters.project);
  set("scope", filters.project === null ? filters.scopeKind : null);
  set("provider", filters.provider);
  set("model", filters.model);
  set("media", filters.mediaType);
  set("segment", filters.segment);
  set(
    "status",
    filters.status === DEFAULT_USAGE_FILTERS.status ? null : filters.status,
  );
  return params;
}

export function parseUsageRecordId(search: string): number | null {
  const raw = new URLSearchParams(search).get("record");
  if (raw === null) return null;
  const parsed = Number(raw);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

export function rangeSince(range: UsageTimeRange, now: Date): string | undefined {
  if (range === "all") return undefined;
  const start = new Date(now);
  start.setHours(0, 0, 0, 0);
  start.setDate(start.getDate() - (RANGE_DAYS[range] - 1));
  return start.toISOString();
}

export function browserTimeZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
}

function viewParam(filters: UsageRecordsFilters): "agent" | undefined {
  return filters.view === "agent" ? "agent" : undefined;
}

function statusesFor(status: UsageStatusFilter): readonly string[] {
  if (status === "all") return ["success", "failed", "cancelled"];
  return [status];
}

function sharedDimensions(filters: UsageRecordsFilters): string {
  return [
    filters.view,
    filters.range,
    filters.project === null ? "-" : `p:${filters.project}`,
    filters.scopeKind ?? "",
    filters.provider ?? "",
    filters.model ?? "",
    filters.mediaType ?? "",
  ].join("|");
}

interface UsageRecordsState {
  filters: UsageRecordsFilters;

  summary: UsageSummary | null;
  summaryLoading: boolean;
  summaryFailed: boolean;

  records: UsageRecord[];
  sessions: UsageAgentSession[];
  recordsLoading: boolean;
  recordsFailed: boolean;
  total: number;
  cursors: (string | null)[];
  pageIndex: number;
  nextCursor: string | null;

  pendingRecords: UsageRecord[];
  pendingFailed: boolean;

  detailId: number | null;
  detail: UsageRecordDetail | null;
  detailLoading: boolean;
  detailFailed: boolean;

  applyFilters: (
    filters: UsageRecordsFilters,
    options?: { refetchSummary?: boolean },
  ) => Promise<void>;
  refresh: () => Promise<void>;
  refreshSummary: () => Promise<void>;
  refreshPending: () => Promise<void>;
  goToPage: (direction: "prev" | "next") => Promise<void>;
  openDetail: (recordId: number) => Promise<void>;
  closeDetail: () => void;
}

const INITIAL = {
  filters: DEFAULT_USAGE_FILTERS,
  summary: null,
  summaryLoading: false,
  summaryFailed: false,
  records: [],
  sessions: [],
  recordsLoading: true,
  recordsFailed: false,
  total: 0,
  cursors: [null] as (string | null)[],
  pageIndex: 0,
  nextCursor: null,
  pendingRecords: [],
  pendingFailed: false,
  detailId: null,
  detail: null,
  detailLoading: false,
  detailFailed: false,
};

interface RefreshRequest<T> {
  key: string;
  target: T;
  resolvers: Array<() => void>;
}

function createRefreshCoordinator<T>(
  run: (target: T, signal: AbortSignal) => Promise<void>,
): (key: string, target: T) => Promise<void> {
  let active: RefreshRequest<T> | null = null;
  let queued: RefreshRequest<T> | null = null;
  let controller: AbortController | null = null;

  const drain = async () => {
    try {
      while (active !== null) {
        const current = active;
        controller = new AbortController();
        try {
          await run(current.target, controller.signal);
        } finally {
          current.resolvers.forEach((resolve) => resolve());
        }
        active = queued;
        queued = null;
      }
    } finally {
      queued?.resolvers.forEach((resolve) => resolve());
      active = null;
      queued = null;
      controller = null;
    }
  };

  return (key, target) =>
    new Promise<void>((resolve) => {
      const request = { key, target, resolvers: [resolve] };
      if (active === null) {
        active = request;
        void drain();
        return;
      }
      if (queued?.key === key) {
        queued.target = target;
        queued.resolvers.push(resolve);
        return;
      }
      queued?.resolvers.forEach((settle) => settle());
      queued = request;
      if (active.key !== key) controller?.abort();
    });
}

interface PageSlot {
  pageIndex: number;
  cursors: (string | null)[];
}

type PageTarget =
  | (PageSlot & { view: "generation"; query: UsageRecordsQuery })
  | (PageSlot & { view: "agent"; query: UsageSessionsQuery });

export const useUsageRecordsStore = create<UsageRecordsState>((set, get) => {
  const recordQuery = (filters: UsageRecordsFilters, cursor: string | null, since: string | undefined): UsageRecordsQuery => ({
    projectName: filters.project ?? undefined,
    scopeKind: filters.scopeKind ?? undefined,
    providers: filters.provider ? [filters.provider] : undefined,
    models: filters.model ? [filters.model] : undefined,
    mediaTypes: filters.mediaType ? [filters.mediaType] : undefined,
    segmentIds: filters.segment ? [filters.segment] : undefined,
    statuses: statusesFor(filters.status),
    since,
    limit: USAGE_PAGE_SIZE,
    cursor: cursor ?? undefined,
    view: viewParam(filters),
  });

  const sessionQuery = (filters: UsageRecordsFilters, cursor: string | null, since: string | undefined): UsageSessionsQuery => ({
    projectName: filters.project ?? undefined,
    providers: filters.provider ? [filters.provider] : undefined,
    models: filters.model ? [filters.model] : undefined,
    since,
    limit: USAGE_PAGE_SIZE,
    cursor: cursor ?? undefined,
  });

  const runSummary = async (query: UsageSummaryQuery, signal: AbortSignal) => {
    set({ summaryLoading: true, summaryFailed: false });
    try {
      const summary = await API.getUsageSummary(query, { signal });
      if (signal.aborted) return;
      set({ summary, summaryLoading: false });
    } catch {
      if (signal.aborted) return;
      set({ summary: null, summaryLoading: false, summaryFailed: true });
    }
  };
  const scheduleSummary = createRefreshCoordinator(runSummary);
  const fetchSummary = (filters: UsageRecordsFilters, since = rangeSince(filters.range, new Date())) => {
    const query: UsageSummaryQuery = {
      projectName: filters.project ?? undefined,
      scopeKind: filters.scopeKind ?? undefined,
      provider: filters.provider ?? undefined,
      model: filters.model ?? undefined,
      mediaType: filters.mediaType ?? undefined,
      since,
      tz: browserTimeZone(),
      view: viewParam(filters),
    };
    return scheduleSummary(JSON.stringify(query), query);
  };

  let loadedSince: string | undefined;
  const runPage = async (target: PageTarget, signal: AbortSignal) => {
    set({ recordsLoading: true, recordsFailed: false });
    const paging = (page: { total: number; next_cursor: string | null }) => ({
      total: page.total,
      nextCursor: page.next_cursor,
      pageIndex: target.pageIndex,
      cursors: target.cursors,
      recordsLoading: false,
    });
    try {
      if (target.view === "agent") {
        const page = await API.getUsageSessions(target.query, { signal });
        if (signal.aborted) return;
        loadedSince = target.query.since;
        set({ sessions: page.items, ...paging(page) });
      } else {
        const page = await API.getUsageRecords(target.query, { signal });
        if (signal.aborted) return;
        loadedSince = target.query.since;
        set({ records: page.items, ...paging(page) });
      }
    } catch {
      if (signal.aborted) return;
      const failed = { total: 0, nextCursor: null, recordsLoading: false, recordsFailed: true };
      set(target.view === "agent" ? { sessions: [], ...failed } : { records: [], ...failed });
    }
  };
  const schedulePage = createRefreshCoordinator(runPage);
  let pendingPage: { target: PageTarget } | null = null;
  const requestPage = (target: PageTarget) => {
    const request = { target };
    pendingPage = request;
    const { view, query, pageIndex } = target;
    const key = JSON.stringify({ view, query, pageIndex });
    return schedulePage(key, target).finally(() => {
      if (pendingPage === request) pendingPage = null;
    });
  };
  const fetchPage = (
    filters: UsageRecordsFilters,
    cursor: string | null,
    pageIndex: number,
    cursors: (string | null)[],
    since = rangeSince(filters.range, new Date()),
  ) => {
    const target: PageTarget =
      filters.view === "agent"
        ? { view: "agent", query: sessionQuery(filters, cursor, since), pageIndex, cursors }
        : { view: "generation", query: recordQuery(filters, cursor, since), pageIndex, cursors };
    return requestPage(target);
  };

  const pendingQuery = (filters: UsageRecordsFilters) => filters.view === "agent"
    ? null
    : recordQuery({ ...filters, status: "pending" }, null, undefined);
  const runPending = async (query: UsageRecordsQuery | null, signal: AbortSignal) => {
    if (!query) return;
    try {
      const pendingRecords: UsageRecord[] = [];
      let cursor: string | undefined;
      do {
        const page = await API.getUsageRecords({ ...query, cursor }, { signal });
        if (signal.aborted) return;
        pendingRecords.push(...page.items);
        cursor = page.next_cursor ?? undefined;
      } while (cursor);
      set({ pendingRecords, pendingFailed: false });
    } catch (error) {
      if (signal.aborted || isAbortError(error)) return;
      set({ pendingFailed: true });
    }
  };
  const schedulePending = createRefreshCoordinator(runPending);
  const fetchPending = (filters: UsageRecordsFilters) => {
    const query = pendingQuery(filters);
    return schedulePending(JSON.stringify(query), query);
  };

  let detailAbort: AbortController | null = null;

  return {
    ...INITIAL,

    applyFilters: async (filters, options = {}) => {
      const previous = get().filters;
      const summaryStale = sharedDimensions(previous) !== sharedDimensions(filters);
      const first = get().summary === null && !get().summaryLoading;
      set({
        filters, pageIndex: 0, cursors: [null], nextCursor: null,
        ...(previous.view !== filters.view ? { summary: null, recordsLoading: true, records: [], sessions: [], total: 0 } : {}),
        ...(JSON.stringify(pendingQuery(previous)) !== JSON.stringify(pendingQuery(filters))
          ? { pendingRecords: [], pendingFailed: false } : {}),
      });
      await Promise.all([
        summaryStale || first || options.refetchSummary
          ? fetchSummary(filters)
          : Promise.resolve(),
        fetchPage(filters, null, 0, [null]),
        fetchPending(filters),
      ]);
    },

    refresh: async () => {
      const { filters, cursors, pageIndex } = get();
      const since = rangeSince(filters.range, new Date());
      const target = pendingPage?.target;
      const previousSince = target ? target.query.since : loadedSince;
      const refreshPage = previousSince !== since
        ? fetchPage(filters, null, 0, [null], since)
        : target
          ? requestPage(target)
          : fetchPage(filters, cursors[pageIndex] ?? null, pageIndex, cursors, since);
      await Promise.all([
        fetchSummary(filters, since),
        refreshPage,
        fetchPending(filters),
      ]);
    },

    refreshSummary: async () => {
      await fetchSummary(get().filters);
    },

    refreshPending: async () => {
      if (get().filters.view === "agent") return;
      await fetchPending(get().filters);
    },

    goToPage: async (direction) => {
      const { filters, cursors, pageIndex, nextCursor } = get();
      if (loadedSince !== rangeSince(filters.range, new Date())) {
        await get().refresh();
        return;
      }
      if (direction === "prev") {
        if (pageIndex === 0) return;
        await fetchPage(filters, cursors[pageIndex - 1] ?? null, pageIndex - 1, cursors);
        return;
      }
      if (nextCursor === null) return;
      const grown = cursors.slice(0, pageIndex + 1).concat(nextCursor);
      await fetchPage(filters, nextCursor, pageIndex + 1, grown);
    },

    openDetail: async (recordId) => {
      if (get().detailId === recordId && get().detail !== null) return;
      detailAbort?.abort();
      const controller = new AbortController();
      detailAbort = controller;
      set({ detailId: recordId, detail: null, detailLoading: true, detailFailed: false });
      try {
        const detail = await API.getUsageRecord(recordId, { signal: controller.signal });
        if (controller.signal.aborted) return;
        set({ detail, detailLoading: false });
      } catch {
        if (controller.signal.aborted) return;
        set({ detailLoading: false, detailFailed: true });
      }
    },

    closeDetail: () => {
      detailAbort?.abort();
      detailAbort = null;
      set({ detailId: null, detail: null, detailLoading: false, detailFailed: false });
    },
  };
});
