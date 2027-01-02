import { MODEL_MEDIA_TYPES as MEDIA_ORDER } from "@/types/providers/custom-provider";
import { ModelBatchBar, type BatchAction } from "./ModelBatchBar";
import { ProviderModelsSkeleton } from "../shared/StudioSkeleton";
import { memo, useCallback, useDeferredValue, useEffect, useId, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { AlertTriangle, ChevronRight, CloudDownload, Loader2, Play, Plus, Square } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import { cn } from "cn";
import { TruncatedText } from "@/components/shared/TruncatedText";
import { API } from "@/api";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ProviderSearch } from "./ProviderSearch";
import { Switch } from "@/components/ui/switch";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { useAppStore } from "@/stores/app-store";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import type {
  BuiltinEndpointOption,
  CatalogEntryHit,
  CustomEndpointInfo,
  MediaType,
  NewCatalogEntry,
  ProviderModelItem,
} from "@/types";
import { errMsg, voidCall } from "@/utils/async";
import { ComfyuiModelDialog, ComfyuiWorkflowImport } from "./ComfyuiWorkflowImport";
import { AddModelDialog } from "./AddModelDialog";
import { FetchModelsDialog } from "./FetchModelsDialog";
import { ManualEntryDialog } from "./ManualEntryDialog";
import { ModelTestConfirmDialog } from "./ModelTestConfirmDialog";
import { ModelTestStatusBadge } from "./ModelTestStatusBadge";
import { ProviderModelFlags } from "./ProviderModelFlags";
import { MEDIA_COLOR, MEDIA_LABEL_KEY, priceSummaryText } from "./providerModelDisplay";
import { ProviderModelSheet, type CustomProviderContext, type OpenProviderModel } from "./ProviderModelSheet";
import { useModelConnectionTests, type ModelTestRowState } from "./useModelConnectionTests";

type Filter = "all" | "enabled";

const MODEL_ROW_STYLE: CSSProperties = {
  contentVisibility: "auto",
  containIntrinsicSize: "auto 60px",
};

interface ProviderModelRowProps {
  model: ProviderModelItem;
  selected: boolean;
  isPending: boolean;
  rowTestState: ModelTestRowState | undefined;
  saving: boolean;
  testingRunning: boolean;
  subscription: boolean;
  isCustom: boolean;
  endpointLabel: string | undefined;
  t: TFunction<["dashboard", "common"]>;
  onToggleSelected: (modelId: string, checked: boolean) => void;
  onToggleEnabled: (model: ProviderModelItem, checked: boolean) => void;
  onOpenSheet: (modelId: string) => void;
  onRequestTest: (model: ProviderModelItem) => void;
}

const ProviderModelRow = memo(function ProviderModelRow({
  model,
  selected,
  isPending,
  rowTestState,
  saving,
  testingRunning,
  subscription,
  isCustom,
  endpointLabel,
  t,
  onToggleSelected,
  onToggleEnabled,
  onOpenSheet,
  onRequestTest,
}: ProviderModelRowProps) {
  const name = model.display_name ?? model.model_id;
  const price = !subscription && model.price ? priceSummaryText(t, model.price) : "";
  const versionUnmet = !model.min_app_version_satisfied;
  const rowBusy = rowTestState?.status === "running" || rowTestState?.status === "queued";

  const details = (
    <span className="flex min-w-0 flex-1 flex-col gap-0.5">
      <span className="flex min-w-0 flex-wrap items-center gap-1.5">
        <TruncatedText
          text={name}
          focusable={versionUnmet}
          className={cn("text-sm", !model.enabled && "text-muted-foreground")}
        />
        {isCustom && model.media_type !== "decision" && model.is_default && (
          <span className="inline-flex h-5 shrink-0 items-center rounded-full bg-primary/15 px-1.5 text-xs text-primary">
            {t("pm_default_badge")}
          </span>
        )}
        {versionUnmet && (
          <span className="inline-flex h-5 shrink-0 items-center gap-1 rounded-full border border-warn/50 px-1.5 text-xs whitespace-nowrap text-warn">
            <AlertTriangle aria-hidden className="size-3" />
            {t("pm_requires_app", { version: model.min_app_version })}
          </span>
        )}
        <ProviderModelFlags flags={model.flags} shutdownDate={model.lifecycle.shutdown_date} />
      </span>
      <span className="flex min-w-0 flex-wrap items-center gap-x-3 text-xs text-muted-foreground">
        {name !== model.model_id && (
          <TruncatedText text={model.model_id} focusable={versionUnmet} className="font-mono" />
        )}
        {price && <span>{price}</span>}
        {endpointLabel && endpointLabel !== name && (
          <span className="wrap-anywhere">{endpointLabel}</span>
        )}
      </span>
    </span>
  );

  return (
    <li
      style={MODEL_ROW_STYLE}
      className={cn(
        "flex min-h-15 flex-col justify-center gap-1.5 py-2 pr-3 pl-3.5 transition-colors hover:bg-muted/45",
        selected && "bg-primary/5",
      )}
    >
      <div className="flex items-center gap-2.5">
        {versionUnmet ? <span aria-hidden className="size-4 shrink-0" /> : (
          <Checkbox
            className="border-muted-foreground/70"
            checked={selected}
            disabled={saving || testingRunning}
            aria-label={t("pm_select_model", { name })}
            onCheckedChange={(checked) => onToggleSelected(model.model_id, checked === true)}
          />
        )}
        <Switch
          size="sm"
          checked={model.enabled}
          disabled={versionUnmet || saving || isPending}
          aria-label={t("pm_enable_model", { name })}
          onCheckedChange={(checked) => onToggleEnabled(model, checked)}
        />
        {versionUnmet ? (
          <div className="flex min-w-0 flex-1 items-center gap-2 px-2 py-1">{details}</div>
        ) : (
          <>
            <button
              type="button"
              aria-haspopup="dialog"
              onClick={() => onOpenSheet(model.model_id)}
              className="flex min-w-0 flex-1 items-center gap-2 rounded-md px-2 py-1 text-left focus-ring"
            >
              {details}
              <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
            </button>
            <Button
              size="xs"
              variant="ghost"
              className="text-muted-foreground hover:text-foreground"
              disabled={saving || testingRunning || rowBusy}
              onClick={() => onRequestTest(model)}
            >
              {rowBusy ? (
                <Loader2 aria-hidden data-icon="inline-start" className="animate-spin" />
              ) : <Play aria-hidden data-icon="inline-start" />}
              {t("pm_test_row_button")}
            </Button>
          </>
        )}
      </div>
      {!versionUnmet && rowTestState && rowTestState.status !== "idle" && (
        <ModelTestStatusBadge state={rowTestState} className="ml-6" />
      )}
    </li>
  );
});

interface Props {
  takeInitial?: () => ReturnType<typeof API.listProviderModels> | null;
  providerId: string;
  providerName: string;
  custom?: CustomProviderContext;
  initialModelId?: string;
  connectionVersion?: number;
  onModelsChanged?: () => void;
  providerMultiplier?: number;
  subscription?: boolean;
  mediaTypes?: readonly string[];
}

export function ProviderModelList({
  takeInitial,
  providerId,
  providerName,
  custom,
  initialModelId,
  connectionVersion = 0,
  onModelsChanged,
  providerMultiplier,
  subscription,
  mediaTypes,
}: Props) {
  const { t } = useTranslation(["dashboard", "common"]);
  const pushToast = useAppStore((s) => s.pushToast);
  const endpoints = useEndpointCatalogStore((s) => s.endpoints);
  const [models, setModels] = useState<ProviderModelItem[] | null>(null);
  const [discoverable, setDiscoverable] = useState(false);
  const [endpointOptions, setEndpointOptions] = useState<Partial<Record<MediaType, BuiltinEndpointOption[]>>>({});
  const comfyui = custom?.protocol === "comfyui";
  const [workflow, setWorkflow] = useState<CustomEndpointInfo | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [fetchOpen, setFetchOpen] = useState(false);
  const [manual, setManual] = useState<{ query: string } | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [filter, setFilter] = useState<Filter>("all");
  const [mediaFilter, setMediaFilter] = useState<ProviderModelItem["media_type"] | "all">("all");
  const [query, setQuery] = useState("");
  const [pending, setPending] = useState<ReadonlySet<string>>(new Set());
  const [connection, setConnection] = useState({ providerId, connectionVersion });
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(() => new Set());
  const [confirmState, setConfirmState] = useState<{
    targets: readonly ProviderModelItem[];
    isBatch: boolean;
    hasUnsavedChanges?: boolean;
  } | null>(null);
  if (connection.providerId !== providerId || connection.connectionVersion !== connectionVersion) {
    setConnection({ providerId, connectionVersion });
    if (connection.providerId !== providerId) {
      setModels(null);
      setDiscoverable(false);
      setEndpointOptions({});
      setFilter("all");
      setMediaFilter("all");
      setQuery("");
      setLoadError(null);
      setSelectedIds(new Set());
    }
    setFetchOpen(false);
    setConfirmState(null);
  }
  const testRunner = useModelConnectionTests(providerId, { connectionVersion });
  const headingId = useId();
  const sheetKeyRef = useRef(0);
  const [openModel, setOpenModel] = useState<OpenProviderModel | null>(() =>
    initialModelId ? { modelId: initialModelId, key: 0 } : null,
  );
  const openSheet = useCallback((modelId: string) => {
    sheetKeyRef.current += 1;
    setOpenModel({ modelId, key: sheetKeyRef.current });
  }, []);

  const listLoadingRef = useRef(false);
  useEffect(() => {
    const controller = new AbortController();
    listLoadingRef.current = true;
    voidCall(
      (takeInitial?.() ?? API.listProviderModels(providerId, { signal: controller.signal }))
        .then((res) => {
          if (controller.signal.aborted) return;
          setModels(res.models);
          setDiscoverable(res.discoverable);
          setEndpointOptions(res.endpoint_options ?? {});
          setLoadError(null);
        })
        .catch((err: unknown) => {
          if (!controller.signal.aborted) setLoadError(errMsg(err));
        })
        .finally(() => {
          if (!controller.signal.aborted) listLoadingRef.current = false;
        }),
    );
    return () => controller.abort();
  }, [providerId, connectionVersion, reloadKey, providerMultiplier, takeInitial]);

  const hasEndpoints = models?.some((m) => m.endpoint) ?? false;
  useEffect(() => {
    if (hasEndpoints) voidCall(useEndpointCatalogStore.getState().fetch());
  }, [hasEndpoints]);

  const setEnabled = useCallback(
    async (model: ProviderModelItem, enabled: boolean) => {
      setPending((prev) => new Set(prev).add(model.model_id));
      try {
        const updated = await API.setProviderModelEnabled(providerId, model.model_id, enabled);
        useAppStore.getState().invalidateCapabilities();
        setModels((prev) => prev?.map((m) => (m.model_id === updated.model_id ? updated : m)) ?? prev);
        if (listLoadingRef.current) setReloadKey((k) => k + 1);
        onModelsChanged?.();
      } catch (err) {
        pushToast(
          t("pm_toggle_failed", { name: model.display_name ?? model.model_id, message: errMsg(err) }),
          "error",
        );
      } finally {
        setPending((prev) => {
          const next = new Set(prev);
          next.delete(model.model_id);
          return next;
        });
      }
    },
    [providerId, pushToast, t, onModelsChanged],
  );

  const handleSheetSaved = useCallback(
    (model: ProviderModelItem, previousModelId: string) => {
      setModels((prev) => prev?.map((m) => (m.model_id === previousModelId ? model : m)) ?? prev);
      setOpenModel((prev) => (prev && prev.modelId === previousModelId ? { ...prev, modelId: model.model_id } : prev));
      if (previousModelId !== model.model_id) {
        setSelectedIds((prev) => {
          if (!prev.has(previousModelId)) return prev;
          const next = new Set(prev);
          next.delete(previousModelId);
          next.add(model.model_id);
          return next;
        });
      }
      testRunner.invalidateModel(previousModelId);
      if (model.model_id !== previousModelId) {
        testRunner.invalidateModel(model.model_id);
      }
      setReloadKey((k) => k + 1);
      onModelsChanged?.();
    },
    [onModelsChanged, testRunner],
  );
  const toggleSelected = useCallback((modelId: string, checked: boolean) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (checked) next.add(modelId);
      else next.delete(modelId);
      return next;
    });
  }, []);

  const requestTest = useCallback(
    (targets: readonly ProviderModelItem[], options: { isBatch?: boolean; hasUnsavedChanges?: boolean } = {}) => {
      const snapshot = [...targets];
      if (testRunner.running || snapshot.length === 0) return;
      setConfirmState({
        targets: snapshot,
        isBatch: Boolean(options.isBatch) || snapshot.length > 1,
        hasUnsavedChanges: options.hasUnsavedChanges,
      });
    },
    [testRunner.running],
  );
  const handleToggleEnabled = useCallback(
    (model: ProviderModelItem, checked: boolean) => voidCall(setEnabled(model, checked)),
    [setEnabled],
  );
  const handleRequestSingleTest = useCallback(
    (model: ProviderModelItem) => requestTest([model], { isBatch: false }),
    [requestTest],
  );

  const selectedModels = useMemo(
    () => (models ?? []).filter((m) => m.min_app_version_satisfied && selectedIds.has(m.model_id)),
    [models, selectedIds],
  );

  const handleSheetRemoved = useCallback(
    (modelId: string) => {
      setModels((prev) => prev?.filter((m) => m.model_id !== modelId) ?? prev);
      setSelectedIds((prev) => {
        if (!prev.has(modelId)) return prev;
        const next = new Set(prev);
        next.delete(modelId);
        return next;
      });
      testRunner.invalidateModel(modelId);
      onModelsChanged?.();
    },
    [onModelsChanged, testRunner],
  );
  const closeSheet = useCallback(() => setOpenModel(null), []);

  const handleAdded = useCallback(
    (model: ProviderModelItem) => {
      useAppStore.getState().invalidateCapabilities();
      setModels((prev) => {
        if (!prev) return prev;
        return prev.some((m) => m.model_id === model.model_id)
          ? prev.map((m) => (m.model_id === model.model_id ? model : m))
          : [...prev, model];
      });
      setReloadKey((k) => k + 1);
      openSheet(model.model_id);
      onModelsChanged?.();
    },
    [onModelsChanged, openSheet],
  );

  const [saving, setSaving] = useState(false);
  const batchBusy = saving || pending.size > 0;
  const changed = () => {
    useAppStore.getState().invalidateCapabilities();
    setReloadKey((k) => k + 1);
    onModelsChanged?.();
  };
  const applyBatch = async (action: BatchAction, targets: ProviderModelItem[]) => {
    const ids = targets.map((m) => m.model_id);
    setSaving(true);
    try {
      await API.batchProviderModels(providerId, action, ids);
      if (action === "delete") {
        ids.forEach(testRunner.invalidateModel);
        setSelectedIds(new Set());
      }
      changed();
      const message = { enable: "pm_batch_enabled", disable: "pm_batch_disabled", delete: "pm_batch_deleted" } as const;
      pushToast(t(message[action], { count: ids.length }), "success");
    } catch (err) {
      pushToast(errMsg(err), "error");
    } finally {
      setSaving(false);
    }
  };
  const sync = async () => {
    setSaving(true);
    try {
      const result = await API.syncProviderModels(providerId);
      if (result.added || result.updated || result.removed) changed();
      return result;
    } finally {
      setSaving(false);
    }
  };

  const addWithEntry = useCallback(
    async (query: string, entry: Pick<NewCatalogEntry, "maker" | "name" | "media_type">, create?: NewCatalogEntry) => {
      try {
        if (create) await API.createCatalogEntry(create);
        const res = await API.addProviderModel(providerId, {
          model_id: query || entry.name,
          media_type: entry.media_type,
          entry_binding: `${entry.maker}/${entry.name}`,
        });
        handleAdded(res.model);
      } catch (err) {
        pushToast(t("pm_add_failed", { message: errMsg(err) }), "error");
      }
    },
    [providerId, handleAdded, pushToast, t],
  );

  const sheet = (
    <>
      {comfyui && addOpen && (
        <ComfyuiModelDialog
          providerId={providerId}
          initial={workflow}
          onAdded={handleAdded}
          onClose={() => {
            setAddOpen(false);
            setWorkflow(null);
          }}
        />
      )}
      <AddModelDialog
        open={addOpen && !comfyui}
        onOpenChange={setAddOpen}
        providerId={providerId}
        providerName={providerName}
        builtin={!custom}
        protocol={custom?.protocol}
        builtinEndpointOptions={endpointOptions}
        models={models ?? []}
        onAdded={handleAdded}
        onManualEntry={(query) => {
          setAddOpen(false);
          setManual({ query });
        }}
      />
      {manual && (
        <ManualEntryDialog
          open
          onOpenChange={(open) => !open && setManual(null)}
          mediaTypes={mediaTypes}
          initialName={manual.query}
          onConfirm={(entry) => voidCall(addWithEntry(manual.query, entry, entry))}
          onUseExisting={(hit: CatalogEntryHit) => voidCall(addWithEntry(manual.query, hit))}
        />
      )}
      <FetchModelsDialog
        open={fetchOpen}
        onOpenChange={setFetchOpen}
        providerName={providerName}
        sync={sync}
      />
      <ModelTestConfirmDialog
        targets={confirmState?.targets ?? null}
        hasUnsavedChanges={confirmState?.hasUnsavedChanges}
        onCancel={() => setConfirmState(null)}
        onConfirm={(targets) => {
          const isBatch = confirmState?.isBatch ?? targets.length > 1;
          setConfirmState(null);
          voidCall(testRunner.runModels(targets, { isBatch }));
        }}
      />
      <ProviderModelSheet
        providerId={providerId}
        providerName={providerName}
        open={openModel}
        custom={custom}
        testStates={testRunner.rowStates}
        testingRunning={testRunner.running}
        onRequestModelTest={(model, options) => requestTest([model], { isBatch: false, ...options })}
        onStopModelTest={testRunner.stop}
        onClose={closeSheet}
        onSaved={handleSheetSaved}
        onRemoved={handleSheetRemoved}
      />
    </>
  );

  const endpointLabels = useMemo(() => {
    const map = new Map<string, string>();
    for (const endpoint of endpoints) {
      map.set(endpoint.key, endpoint.display_name ?? t(endpoint.display_name_key));
    }
    return map;
  }, [endpoints, t]);
  const hasComfyuiEndpoint = useMemo(() => endpoints.some((e) => e.kind === "comfyui"), [endpoints]);

  const deferredQuery = useDeferredValue(query);
  const showToolbar = !loadError && !!models?.length;
  const showSearch = showToolbar && (models.length >= 6 || query.length > 0);
  const enabledCount = useMemo(() => (models ? models.filter((m) => m.enabled).length : 0), [models]);
  const mediaOptions = useMemo(
    () => (models ? MEDIA_ORDER.filter((type) => models.some((m) => m.media_type === type)) : []),
    [models],
  );
  const needle = showSearch ? deferredQuery.trim().toLowerCase() : "";
  const media = mediaOptions.length > 1 && mediaFilter !== "all" && mediaOptions.includes(mediaFilter)
    ? mediaFilter : "all";
  const visible = useMemo(() => {
    if (!models) return [];
    return models.filter((m) =>
      (filter === "all" || m.enabled) &&
      (media === "all" || m.media_type === media) &&
      (!needle || m.model_id.toLowerCase().includes(needle) || m.display_name?.toLowerCase().includes(needle)),
    );
  }, [models, filter, media, needle]);
  const groupedVisible = useMemo(() => {
    const groups = new Map<ProviderModelItem["media_type"], ProviderModelItem[]>();
    for (const model of visible) {
      const list = groups.get(model.media_type);
      if (list) list.push(model);
      else groups.set(model.media_type, [model]);
    }
    return MEDIA_ORDER.flatMap((type) => {
      const group = groups.get(type);
      return group?.length ? [[type, group] as const] : [];
    });
  }, [visible]);

  const actions = (
    <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
      {comfyui && (
        <ComfyuiWorkflowImport onImported={(record) => {
          setWorkflow(record);
          setAddOpen(true);
        }} />
      )}
      {discoverable && !comfyui && (
        <Button size="sm" variant="outline" disabled={batchBusy || testRunner.running} onClick={() => setFetchOpen(true)}>
          <CloudDownload aria-hidden data-icon="inline-start" />
          {t("pm_fetch_models")}
        </Button>
      )}
      <Button size="sm" variant="outline" disabled={comfyui && !hasComfyuiEndpoint} onClick={() => setAddOpen(true)}>
        <Plus aria-hidden data-icon="inline-start" />
        {t(comfyui ? "provider_choose_workflow" : "pm_add_model")}
      </Button>
    </div>
  );

  const header = (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h3 id={headingId} className="text-base font-semibold">
          {t("pm_heading")}
        </h3>
        <p className="text-xs text-muted-foreground">{t(subscription ? "provider_included" : "provider_estimate")}</p>
      </div>
      {!showToolbar && (loadError || models) && actions}
      {showSearch && (
        <ProviderSearch label={t("search_models")}
          className="ml-auto w-48 sm:w-56" query={query} setQuery={setQuery} />
      )}
    </div>
  );

  const withSheet = (content: ReactNode) => (
    <>
      {content}
      {sheet}
    </>
  );

  const barClass = "surface-well sg-settings-enter flex flex-wrap items-center justify-between gap-2 px-3 py-2";
  const runningControls = testRunner.running ? (
    <div className={barClass}>
      {testRunner.batchProgress && (
        <span className="text-xs text-muted-foreground tabular-nums">
          {t("pm_test_batch_progress", {
            completed: testRunner.batchProgress.completed,
            total: testRunner.batchProgress.total,
          })}
        </span>
      )}
      <Button className="ml-auto" size="sm" variant="outline" onClick={testRunner.stop}>
        <Square aria-hidden data-icon="inline-start" />
        {t("pm_test_stop")}
      </Button>
    </div>
  ) : null;

  if (loadError) {
    return withSheet(
      <section aria-labelledby={headingId} className="flex flex-col gap-3">
        {header}
        {runningControls}
        <div role="alert" className="flex flex-col items-start gap-2">
          <p className="text-sm text-destructive">{t("pm_load_failed", { message: loadError })}</p>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              setLoadError(null);
              setReloadKey((k) => k + 1);
            }}
          >
            {t("common:retry")}
          </Button>
        </div>
      </section>
    );
  }

  if (!models) {
    return withSheet(
      <section aria-labelledby={headingId} className="flex flex-col gap-3">
        {header}
        <ProviderModelsSkeleton actions={actions} runningControls={runningControls} />
      </section>
    );
  }

  const isCustom = Boolean(custom);
  const isSubscription = Boolean(subscription);

  return withSheet(
    <section aria-labelledby={headingId} className="flex flex-col gap-3">
      {header}
      {showToolbar && (
        <div className="flex flex-wrap items-center gap-2">
          <SegmentedControl<Filter>
            label={t("pm_filter_label")}
            value={filter}
            options={[
              { value: "all", label: t("pm_filter_all"), meta: models.length },
              { value: "enabled", label: t("pm_filter_enabled"), meta: enabledCount },
            ]}
            onChange={setFilter}
          />
          {mediaOptions.length > 1 && (
            <SegmentedControl
              className="max-w-full overflow-x-auto"
              label={t("pm_fetch_media_filter_label")}
              value={media}
              options={[
                { value: "all", label: t("pm_filter_all") },
                ...mediaOptions.map((type) => ({
                  value: type,
                  label: t(MEDIA_LABEL_KEY[type]),
                  badge: <span aria-hidden className={cn("size-1.5 rounded-full", MEDIA_COLOR[type])} />,
                })),
              ]}
              onChange={setMediaFilter}
            />
          )}
          {actions}
        </div>
      )}

      {runningControls ?? (showToolbar && (
        <ModelBatchBar
          visible={visible}
          selected={selectedModels}
          disabled={batchBusy}
          onSelect={setSelectedIds}
          onApply={(action, targets) => voidCall(applyBatch(action, targets))}
          onTest={() => requestTest(selectedModels, { isBatch: true })}
        />
      ))}

      {visible.length === 0 && (
        <p className="rounded-lg border border-dashed border-input px-4 py-6 text-center text-sm text-muted-foreground">
          {models.length === 0 ? t("pm_empty") : needle || media !== "all" ? t("no_models_match") : t("pm_empty_enabled")}
        </p>
      )}

      {groupedVisible.map(([groupMedia, group]) => {
        const groupHeadingId = `${headingId}-${groupMedia}`;
        return (
          <div key={groupMedia} className="flex flex-col gap-1">
            <h4 id={groupHeadingId} className="px-1 text-xs text-muted-foreground">
              {t(MEDIA_LABEL_KEY[groupMedia])}
              <span className="ml-1.5 tabular-nums">{group.length}</span>
            </h4>
            <ul aria-labelledby={groupHeadingId} className="surface-raised flex flex-col divide-y divide-border/60 overflow-hidden ring-1 ring-border/60">
              {group.map((model) => (
                <ProviderModelRow
                  key={model.model_id}
                  model={model}
                  selected={selectedIds.has(model.model_id)}
                  isPending={pending.has(model.model_id)}
                  rowTestState={testRunner.rowStates[model.model_id]}
                  saving={saving}
                  testingRunning={testRunner.running}
                  subscription={isSubscription}
                  isCustom={isCustom}
                  endpointLabel={model.endpoint ? (endpointLabels.get(model.endpoint) ?? model.endpoint) : undefined}
                  t={t}
                  onToggleSelected={toggleSelected}
                  onToggleEnabled={handleToggleEnabled}
                  onOpenSheet={openSheet}
                  onRequestTest={handleRequestSingleTest}
                />
              ))}
            </ul>
          </div>
        );
      })}
    </section>
  );
}
