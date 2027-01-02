import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useSearch } from "wouter";
import { useShallow } from "zustand/react/shallow";
import { cn } from "cn";

import { selectActiveTasks, useTasksStore } from "@/stores/tasks-store";
import {
  parseUsageFilters,
  parseUsageRecordId,
  useUsageRecordsStore,
  viewPatch,
  writeUsageFilters,
} from "@/stores/usage-records-store";
import type { UsageRecordsFilters } from "@/stores/usage-records-store";
import type { TaskItem, UsageView } from "@/types";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { SettingsPageHeader } from "./SettingRows";
import { CancelConfirmDialog } from "../shared/CancelConfirmDialog";
import { UsageAttentionCard } from "./usage/UsageAttentionCard";
import { UsageBreakdownCard } from "./usage/UsageBreakdownCard";
import { UsageFilterBar } from "./usage/UsageFilterBar";
import { UsageKpiStrip } from "./usage/UsageKpiStrip";
import { UsageRecordDetailModal } from "./usage/UsageRecordDetailModal";
import { UsageRecordsCard } from "./usage/UsageRecordsCard";
import { UsageSessionsCard } from "./usage/UsageSessionsCard";
import { UsageSubscriptionCard } from "./usage/UsageSubscriptionCard";
import { UsageTrendCard } from "./usage/UsageTrendCard";
import { providerLabelResolver } from "./usage/usage-record-format";
import { useRefreshResumedDownloads } from "./usage/use-refresh-resumed-downloads";
import { useTaskCancellation } from "../shared/use-task-cancellation";
import {
  sortByStartedDesc,
  taskToUsageRecordView,
  usageRecordToView,
} from "./usage/usage-record-view";

const PENDING_POLL_MS = 3000;

const VIEWS: { value: UsageView; labelKey: string }[] = [
  { value: "generation", labelKey: "usage_view_generation" },
  { value: "agent", labelKey: "usage_view_agent" },
];

function taskMatchesFilters(task: TaskItem, filters: UsageRecordsFilters): boolean {
  if (filters.project !== null && task.project_name !== filters.project) return false;
  if (filters.scopeKind === "endpoint_trial") return false;
  if (filters.scopeKind === "global" && task.project_name) return false;
  if (filters.scopeKind === "project" && !task.project_name) return false;
  if (filters.mediaType !== null && task.media_type !== filters.mediaType) return false;
  if (filters.provider !== null && task.provider_id !== filters.provider) return false;
  if (filters.segment !== null && task.resource_id !== filters.segment) return false;
  if (filters.model !== null && task.model !== filters.model) return false;
  return true;
}

export function UsageSettingsView() {
  const { t, i18n } = useTranslation("dashboard");
  const [location, navigate] = useLocation();
  const search = useSearch();

  const parsedFilters = useMemo(() => parseUsageFilters(search), [search]);
  const { view, range, project, scopeKind, provider, model, mediaType, segment, status } = parsedFilters;
  const filters = useMemo(
    () => ({ view, range, project, scopeKind, provider, model, mediaType, segment, status }),
    [view, range, project, scopeKind, provider, model, mediaType, segment, status],
  );
  const recordId = useMemo(() => parseUsageRecordId(search), [search]);

  const summary = useUsageRecordsStore((s) => s.filters.view === view ? s.summary : null);
  const records = useUsageRecordsStore((s) => s.records);
  const sessions = useUsageRecordsStore((s) => s.sessions);
  const [sessionRefresh, setSessionRefresh] = useState(0);
  const pendingFailed = useUsageRecordsStore((s) => s.pendingFailed);
  const pendingRecords = useUsageRecordsStore((s) => s.pendingRecords);
  const recordsLoading = useUsageRecordsStore((s) => s.filters.view !== view || s.recordsLoading);
  const recordsFailed = useUsageRecordsStore((s) => s.recordsFailed);
  const summaryLoading = useUsageRecordsStore((s) => s.summaryLoading);
  const summaryFailed = useUsageRecordsStore((s) => s.summaryFailed);
  const total = useUsageRecordsStore((s) => s.total);
  const pageIndex = useUsageRecordsStore((s) => s.pageIndex);
  const nextCursor = useUsageRecordsStore((s) => s.nextCursor);
  const detailId = useUsageRecordsStore((s) => s.detailId);
  const detail = useUsageRecordsStore((s) => s.detail);
  const detailLoading = useUsageRecordsStore((s) => s.detailLoading);
  const detailFailed = useUsageRecordsStore((s) => s.detailFailed);
  const applyFilters = useUsageRecordsStore((s) => s.applyFilters);
  const refresh = useUsageRecordsStore((s) => s.refresh);
  useRefreshResumedDownloads(filters.view === "generation" ? records : [], refresh);
  const refreshSummary = useUsageRecordsStore((s) => s.refreshSummary);
  const refreshPending = useUsageRecordsStore((s) => s.refreshPending);
  const goToPage = useUsageRecordsStore((s) => s.goToPage);
  const openDetail = useUsageRecordsStore((s) => s.openDetail);
  const closeDetail = useUsageRecordsStore((s) => s.closeDetail);

  const truncated = useTasksStore((s) => s.activeTruncated);
  const activeTasks = useTasksStore(
    useShallow(selectActiveTasks),
  );

  const openedRef = useRef(false);
  useEffect(() => {
    const opened = openedRef.current;
    openedRef.current = true;
    void applyFilters(filters, { refetchSummary: !opened });
  }, [filters, applyFilters]);

  useEffect(() => {
    if (recordId === null) {
      closeDetail();
      return;
    }
    void openDetail(recordId);
  }, [recordId, openDetail, closeDetail]);

  const languageRef = useRef(i18n.language);
  useEffect(() => {
    if (languageRef.current === i18n.language) return;
    languageRef.current = i18n.language;
    void refreshSummary();
  }, [i18n.language, refreshSummary]);

  const writeQuery = useCallback(
    (mutate: (params: URLSearchParams) => void) => {
      const params = new URLSearchParams(search);
      mutate(params);
      const qs = params.toString();
      navigate(qs ? `${location}?${qs}` : location, { replace: true });
    },
    [search, location, navigate],
  );

  const onFiltersChange = useCallback(
    (patch: Partial<UsageRecordsFilters>) => {
      writeQuery((params) => writeUsageFilters(params, { ...filters, ...patch }));
    },
    [filters, writeQuery],
  );

  const onOpenDetail = useCallback(
    (id: number) => writeQuery((params) => params.set("record", String(id))),
    [writeQuery],
  );

  const onCloseDetail = useCallback(
    () => writeQuery((params) => params.delete("record")),
    [writeQuery],
  );

  const showInProgress =
    filters.view === "generation" &&
    pageIndex === 0 &&
    (filters.status === "all" || filters.status === "pending");
  const inProgress = useMemo(() => {
    if (!showInProgress) return [];
    return sortByStartedDesc([
      ...activeTasks.flatMap((task) => {
        const view = taskMatchesFilters(task, filters) ? taskToUsageRecordView(task) : null;
        return view === null ? [] : [view];
      }),
      ...pendingRecords.map(usageRecordToView),
    ]);
  }, [showInProgress, activeTasks, filters, pendingRecords]);

  const hasInProgress = inProgress.length > 0;
  useEffect(() => {
    if (!hasInProgress) return;
    const timer = setInterval(() => {
      void refreshPending();
    }, PENDING_POLL_MS);
    return () => clearInterval(timer);
  }, [hasInProgress, refreshPending]);

  const inProgressKeys = useMemo(() => inProgress.map((row) => row.key), [inProgress]);
  const viewKey = `${JSON.stringify(filters)}|${pageIndex}`;
  const lastInProgressRef = useRef<{ viewKey: string; keys: readonly string[] } | null>(null);
  useEffect(() => {
    const previous = lastInProgressRef.current;
    lastInProgressRef.current = { viewKey, keys: inProgressKeys };
    if (previous === null || previous.viewKey !== viewKey) return;
    const current = new Set(inProgressKeys);
    if (previous.keys.some((key) => !current.has(key))) void refresh();
  }, [inProgressKeys, viewKey, refresh]);

  const rows = useMemo(
    () => records.filter((record) => record.status !== "pending").map(usageRecordToView),
    [records],
  );

  const hasAttention = (summary?.attention.length ?? 0) > 0;

  const cancellation = useTaskCancellation(
    filters.project,
    useCallback(
      () => Promise.all([refresh(), useTasksStore.getState().refreshTasks()]).then(() => undefined),
      [refresh],
    ),
  );
  const cancelProject = filters.project;
  const onCancelAll =
    cancelProject === null ||
    activeTasks.every(
      (task) => task.status !== "queued" || !taskMatchesFilters(task, filters),
    )
      ? undefined
      : () => void cancellation.requestAll(cancelProject);

  return (
    <section className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <SettingsPageHeader title={t("settings_nav_usage")} description={t("usage_records_desc")} />
        <SegmentedControl
          label={t("usage_view_label")}
          value={view}
          options={VIEWS.map(({ value, labelKey }) => ({ value, label: t(labelKey) }))}
          onChange={(next) => { if (view !== next) onFiltersChange(viewPatch(next)); }}
        />
      </div>

      <UsageFilterBar
        filters={filters}
        summary={summary}
        segmentRef={
          filters.segment
            ? (records.find((record) => record.segment_id === filters.segment)?.segment_ref ?? null)
            : null
        }
        onChange={onFiltersChange}
        onRefresh={() => {
          if (view === "agent") setSessionRefresh((revision) => revision + 1);
          void refresh();
        }}
        refreshing={summaryLoading || recordsLoading}
      />

      {(summaryFailed || recordsFailed) && (
        <p role="status" className="text-sm text-destructive">
          {t("usage_load_failed")}
        </p>
      )}

      <UsageKpiStrip summary={summary} />

      <UsageSubscriptionCard summary={summary} />

      {summary ? (
        <>
          <UsageTrendCard summary={summary} />

          <div className="grid grid-cols-1 gap-4 @4xl/page:grid-cols-12">
            <div className={cn("flex min-w-0 flex-col", hasAttention ? "@4xl/page:col-span-7" : "@4xl/page:col-span-12")}>
              <UsageBreakdownCard summary={summary} filters={filters} onChange={onFiltersChange} />
            </div>
            {hasAttention && (
              <div className="flex min-w-0 flex-col @4xl/page:col-span-5">
                <UsageAttentionCard summary={summary} onChange={onFiltersChange} />
              </div>
            )}
          </div>
        </>
      ) : !summaryFailed && (
        <p role="status" className="text-sm text-muted-foreground">{t("common:loading")}</p>
      )}

      {showInProgress && pendingFailed && (
        <p role="status" className="text-sm text-destructive">{t("usage_pending_refresh_failed")}</p>
      )}
      {showInProgress && truncated && <p role="status" className="text-sm text-warn">{t("usage_active_incomplete")}</p>}
      {filters.view === "agent" ? (
        <UsageSessionsCard
          filters={filters}
          summary={summary}
          sessions={sessions}
          refreshRevision={sessionRefresh}
          loading={recordsLoading}
          failed={recordsFailed}
          total={total}
          pageIndex={pageIndex}
          hasNext={nextCursor !== null}
          onPage={(direction) => void goToPage(direction)}
        />
      ) : (
        <UsageRecordsCard
          filters={filters}
          summary={summary}
          records={rows}
          inProgress={inProgress}
          loading={recordsLoading}
          failed={recordsFailed}
          total={total}
          pageIndex={pageIndex}
          hasNext={nextCursor !== null}
          onStatusChange={(status) => onFiltersChange({ status })}
          onPage={(direction) => void goToPage(direction)}
          onOpenDetail={onOpenDetail}
          onCancelAll={onCancelAll}
        />
      )}

      {cancellation.request && (
        <CancelConfirmDialog
          request={cancellation.request}
          cancelling={cancellation.cancelling}
          failed={cancellation.failed}
          failureDetail={cancellation.failureDetail}
          onConfirm={cancellation.confirm}
          onDismiss={cancellation.dismiss}
        />
      )}

      {recordId !== null && (
        <UsageRecordDetailModal
          recordId={recordId}
          detail={detailId === recordId ? detail : null}
          loading={detailLoading}
          failed={detailFailed}
          providerLabel={providerLabelResolver(summary)}
          onClose={onCloseDetail}
        />
      )}
    </section>
  );
}
