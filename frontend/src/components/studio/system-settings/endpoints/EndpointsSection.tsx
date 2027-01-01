import { FileRowsSkeleton } from "../../shared/StudioSkeleton";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useSearch } from "wouter";
import { Store, FileJson2, Lock, Plus, Workflow } from "lucide-react";
import { useTranslation } from "react-i18next";
import { API, ApiRequestError } from "@/api";
import { errMsg, voidCall } from "@/utils/async";
import { isoTimestampMicros } from "@/utils/date-format";
import { useAuthStore } from "@/stores/auth-store";
import { useAppStore } from "@/stores/app-store";
import { useEndpointCatalogStore } from "@/stores/endpoint-catalog-store";
import { marketSettingsPath, endpointSettingsPath, providerSettingsPath } from "@/app-routes";
import { SecondaryRail, type SecondaryRailGroup, type SecondaryRailItem } from "@/components/studio/shared/SecondaryRail";
import { DetailPane } from "@/components/studio/shared/DetailPane";
import { Button, buttonVariants } from "@/components/ui/button";
import type {
  AnyEndpointDefinition,
  CustomEndpointInfo,
  CustomProviderInfo,
  EndpointDefinition,
  EndpointDescriptor,
  EndpointInstallation,
  EndpointReference,
  MarketEntry,
  MarketSubmission,
} from "@/types";
import { MarketInstallDialog } from "../market/MarketInstallDialog";
import { isDeclarativeDefinition, newEndpointDefinition } from "./endpoint-definition-draft";
import type { ComfyuiImportDraft } from "./comfyui-import";
import { EndpointDetail, type EndpointSelection } from "./EndpointDetail";
import type { EndpointBackTarget } from "./EndpointHeader";
import { EndpointImport, type Reimport } from "./EndpointImport";
import { notifySavedEndpoint } from "./notify-saved-endpoint";
import { groupUsagesByEndpoint } from "./endpoint-usages";

const COMFYUI_DRAFT_KEY = "comfyui-new";
const NEW_KEY = "new";

// 用户可能在写入完成前重新进入设置。只向当前端点页交付导入的记录，不保留上次挂载的页面。
let activeList: {
  page: { search: string; session: number };
  receive: (record: CustomEndpointInfo, order: number) => void;
  reload: () => Promise<void>;
} | undefined;

// 读取可能跨端点页重挂载。按键比较服务端写入时间，时间相同或缺失时按读取发起顺序。
let readSequence = 0;
type EndpointList = Map<string, { record: CustomEndpointInfo; order: number }>;

function compareWrites(a: CustomEndpointInfo, b: CustomEndpointInfo) {
  const left = isoTimestampMicros(a.updated_at);
  const right = isoTimestampMicros(b.updated_at);
  return left === undefined || right === undefined ? 0 : left - right;
}

function mergeEndpoints(current: EndpointList, incoming: CustomEndpointInfo[] | CustomEndpointInfo, order: number) {
  const full = Array.isArray(incoming);
  const records = full ? incoming : [incoming];
  const next: EndpointList = new Map(records.map((record) => [record.key, { record, order }]));
  for (const [key, previous] of current) {
    const item = next.get(key);
    const keep = item
      ? (compareWrites(previous.record, item.record) || previous.order - order) > 0
      : !full || previous.order > order;
    if (keep) next.set(key, previous);
  }
  return next;
}

function detailInstanceKey(selectedKey: string | null, selection: EndpointSelection, resetEpoch: number): string {
  const key = `${selectedKey ?? ""}:${resetEpoch}`;
  if (selection.mode === "custom" || selection.mode === "comfyui") {
    return `${key}:${selection.record.installation?.installed_at ?? ""}`;
  }
  if (selection.mode === "comfyui-draft") return `${key}:draft-${selection.draft.token}`;
  return `${key}:`;
}

interface MarketUpdateTarget {
  entry: MarketEntry;
  currentDefinition: AnyEndpointDefinition;
  hasUnsavedChanges: boolean;
}

export function EndpointsSection() {
  const { t } = useTranslation(["dashboard", "common"]);
  const [, navigate] = useLocation();
  const search = useSearch();
  const session = useAuthStore((s) => s.sessionVersion);
  const page = useMemo(() => ({ search, session }), [search, session]);
  const pushToast = useAppStore((s) => s.pushToast);

  const catalog = useEndpointCatalogStore((s) => s.endpoints);
  const refreshCatalog = useEndpointCatalogStore((s) => s.refresh);

  const [customEndpoints, setCustomEndpoints] = useState<EndpointList>(() => new Map());
  const [providers, setProviders] = useState<CustomProviderInfo[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [resetEpoch, setResetEpoch] = useState(0);

  const [importing, setImporting] = useState<"new" | Reimport | null>(null);
  const [comfyuiDraft, setComfyuiDraft] = useState<ComfyuiImportDraft | null>(null);
  const draftSeq = useRef(0);

  const [marketUpdateTarget, setMarketUpdateTarget] = useState<MarketUpdateTarget | null>(null);
  const [marketUpdatePending, setMarketUpdatePending] = useState(false);
  const marketUpdateRef = useRef<AbortController | null>(null);

  const params = new URLSearchParams(search);
  const selectedKey = params.get("endpoint");
  const fromParam = params.get("from");
  const fromProviderId = fromParam !== null && /^\d+$/.test(fromParam) ? Number(fromParam) : undefined;

  const [submissions, setSubmissions] = useState<Map<number, MarketSubmission> | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    voidCall(
      API.listMarketSubmissions({ signal: controller.signal }).then(({ submissions: listed }) => {
        if (!controller.signal.aborted) {
          setSubmissions(new Map(listed.flatMap((item) => item.endpoint_id === null ? [] : [[item.endpoint_id, item] as const])));
        }
      }),
      () => {},
    );
    return () => controller.abort();
  }, []);

  const hrefOf = useCallback(
    (key: string | null) => endpointSettingsPath(key ?? undefined, { fromCustomProvider: fromProviderId }),
    [fromProviderId],
  );

  const select = useCallback(
    (key: string | null) => navigate(hrefOf(key), { replace: true }),
    [navigate, hrefOf],
  );

  const latestReload = useRef(0);
  const reload = useCallback(async (signal?: AbortSignal, onReady?: () => void) => {
    const order = ++readSequence;
    latestReload.current = order;
    const { sessionVersion } = useAuthStore.getState();
    const [endpointsRes, providersRes] = await Promise.all([
      API.listCustomEndpoints({ signal }),
      API.listCustomProviders({ signal }),
    ]);
    const current = () =>
      !signal?.aborted && latestReload.current === order && sessionVersion === useAuthStore.getState().sessionVersion;
    if (!current()) return;
    setCustomEndpoints((items) => mergeEndpoints(items, endpointsRes.endpoints, order));
    setProviders(providersRes.providers);
    await refreshCatalog();
    if (current()) onReady?.();
  }, [refreshCatalog]);

  useLayoutEffect(() => {
    const receive = (record: CustomEndpointInfo, order: number) => {
      setCustomEndpoints((items) => mergeEndpoints(items, record, order));
    };
    activeList = { page, receive, reload };
    return () => { if (activeList?.receive === receive) activeList = undefined; };
  }, [page, reload]);

  useEffect(() => {
    const controller = new AbortController();
    // eslint-disable-next-line react-hooks/set-state-in-effect -- reloadKey 变化时点亮加载态并重新拉取，是动作驱动重置
    setLoading(true);
    setLoadError(null);
    voidCall(
      reload(controller.signal)
        .catch((e) => {
          if (!controller.signal.aborted) setLoadError(errMsg(e));
        })
        .finally(() => {
          if (!controller.signal.aborted) setLoading(false);
        }),
    );
    return () => {
      controller.abort();
    };
  }, [reload, reloadKey]);

  // 写入可跨页完成。离开后即使回到同一个地址，也不能再替用户选择端点。
  const importSeq = useRef(0);
  useLayoutEffect(() => () => { importSeq.current++; }, [search]);

  const refreshAfterWrite = (key: string | null, clearDraft = false) => {
    if (page.session !== useAuthStore.getState().sessionVersion) return;
    if (activeList?.page !== page) {
      voidCall(activeList?.reload() ?? refreshCatalog());
      return;
    }
    const attempt = importSeq.current;
    voidCall(reload(undefined, () => {
      if (activeList?.page !== page || attempt !== importSeq.current) return;
      // 提前移除新工作流草稿会使兜底导航在刷新期间抢先选中列表首项。
      if (clearDraft) setComfyuiDraft(null);
      select(key);
    }));
  };

  const importDefinition = async (definition: EndpointDefinition, overwrite?: number) => {
    const attempt = ++importSeq.current;
    const { sessionVersion } = useAuthStore.getState();
    const sameSession = () => sessionVersion === useAuthStore.getState().sessionVersion;
    let saved: CustomEndpointInfo;
    try {
      saved = overwrite === undefined
        ? await API.createCustomEndpoint(definition)
        : await API.updateCustomEndpoint(overwrite, definition);
      if (!saved?.key || !saved.definition || (overwrite !== undefined && saved.id !== overwrite)) {
        throw new Error("Invalid endpoint receipt");
      }
    } catch (error) {
      if (!sameSession()) return;
      const rejected = (error instanceof ApiRequestError && error.status !== undefined && error.status >= 400 && error.status < 500);
      if (rejected && attempt === importSeq.current) {
        pushToast(errMsg(error, t("ce_import_failed")), "error");
        return;
      }
      if (!rejected) {
        if (attempt === importSeq.current) setImporting(null);
        voidCall(activeList?.reload() ?? refreshCatalog());
      }
      const message = rejected ? "ce_import_rejected" : "ce_import_unknown";
      useAppStore.getState().pushNotification(t(message, { name: definition.meta.name }), rejected ? "error" : "warning", {
        scope: "global",
        action: {
          label: t(rejected ? "ce_new_endpoint" : "ce_rail_label"),
          onClick: () => { if (sameSession()) navigate(hrefOf(rejected ? NEW_KEY : null)); },
        },
      });
      return;
    }
    if (!sameSession()) return;
    if (attempt === importSeq.current) setImporting(null);

    const refresh = async () => {
      const order = ++readSequence;
      const [list, available] = await Promise.all([
        API.listCustomEndpoints().catch(() => null),
        useEndpointCatalogStore.getState().refreshAfterWrite(saved.key),
      ]);
      const record = list?.endpoints.find((item) => item.key === saved.key);
      if (!sameSession() || !record) return false;
      // 迟到的回执或重试可能已读到下一次保存。只有无法区分先后时才核对整份定义。
      const change = compareWrites(record, saved);
      if (change < 0 || (change === 0 && JSON.stringify(record.definition) !== JSON.stringify(saved.definition))) return false;
      activeList?.receive(record, order);
      return available && useEndpointCatalogStore.getState().endpoints.some((item) =>
        item.key === record.key && item.display_name === record.display_name && item.media_type === record.media_type,
      );
    };
    const available = await refresh();
    if (!sameSession()) return;
    if (available && attempt === importSeq.current) select(saved.key);
    else notifySavedEndpoint(saved, available, () => navigate(hrefOf(saved.key)), sessionVersion, refresh);
  };

  const usagesByEndpoint = useMemo(() => groupUsagesByEndpoint(providers), [providers]);

  const sectionCatalog = useMemo(
    () => catalog.filter((endpoint) => endpoint.media_type === "video" || endpoint.source === "custom" || endpoint.key === selectedKey),
    [catalog, selectedKey],
  );

  const railGroups = useMemo<SecondaryRailGroup[]>(() => {
    const usageText = (key: string) => {
      const count = usagesByEndpoint.get(key)?.length ?? 0;
      return count > 0 ? t("ce_rail_usage", { count }) : t("ce_rail_unused");
    };
    const toItem = (descriptor: EndpointDescriptor): SecondaryRailItem => {
      const Icon = descriptor.kind === "python" ? Lock : descriptor.kind === "comfyui" ? Workflow : FileJson2;
      return {
        id: descriptor.key,
        label: descriptor.display_name ?? t(descriptor.display_name_key),
        description: usageText(descriptor.key),
        icon: <Icon className="size-4" />,
        href: hrefOf(descriptor.key),
      };
    };
    const draftItem: SecondaryRailItem[] =
      comfyuiDraft && comfyuiDraft.record === null && selectedKey === COMFYUI_DRAFT_KEY
        ? [
            {
              id: COMFYUI_DRAFT_KEY,
              label: comfyuiDraft.definition.meta.name || t("ce_cf_draft_entry"),
              description: t("ce_rail_unsaved"),
              icon: <Workflow className="size-4" />,
              href: hrefOf(COMFYUI_DRAFT_KEY),
            },
          ]
        : [];
    return [
      {
        id: "mine",
        label: t("ce_group_mine"),
        items: [...draftItem, ...sectionCatalog.filter((e) => e.source === "custom").map(toItem)],
        action: {
          id: NEW_KEY,
          label: t("ce_new_endpoint"),
          icon: <Plus className="size-4" />,
          href: hrefOf(NEW_KEY),
        },
        emptyText: t("ce_rail_mine_empty"),
      },
      {
        id: "builtin",
        label: t("ce_group_builtin"),
        items: sectionCatalog.filter((e) => e.source === "builtin").map(toItem),
      },
    ];
  }, [sectionCatalog, usagesByEndpoint, comfyuiDraft, selectedKey, hrefOf, t]);

  const selectedRecord = selectedKey ? customEndpoints.get(selectedKey)?.record ?? null : null;
  const selection = useMemo((): EndpointSelection | null => {
    if (comfyuiDraft && (comfyuiDraft.record?.key ?? COMFYUI_DRAFT_KEY) === selectedKey) {
      return { mode: "comfyui-draft", draft: comfyuiDraft };
    }
    if (selectedKey === NEW_KEY) {
      return { mode: "new", definition: newEndpointDefinition("") };
    }
    const record = selectedRecord;
    if (record) {
      return isDeclarativeDefinition(record.definition)
        ? { mode: "custom", record, definition: record.definition }
        : { mode: "comfyui", record, definition: record.definition };
    }
    const descriptor = sectionCatalog.find((e) => e.key === selectedKey);
    if (!descriptor) return null;
    return descriptor.kind === "python"
      ? { mode: "python", descriptor }
      : { mode: "builtin", descriptor };
  }, [selectedKey, selectedRecord, sectionCatalog, comfyuiDraft]);

  const firstKey = railGroups.find((group) => group.items.length > 0)?.items[0]?.id ?? null;
  const needsFallback = selectedKey === null || (selectedKey === COMFYUI_DRAFT_KEY && selection === null);
  useEffect(() => {
    if (loading || loadError || !needsFallback || firstKey === null) return;
    select(firstKey);
  }, [loading, loadError, needsFallback, firstKey, select]);

  const back = useMemo((): EndpointBackTarget | null => {
    if (fromProviderId === undefined) return null;
    const provider = providers.find((p) => p.id === fromProviderId);
    return provider ? { providerId: provider.id, providerName: provider.display_name } : null;
  }, [fromProviderId, providers]);


  useEffect(() => {
    marketUpdateRef.current?.abort();
  }, [selectedKey]);

  useEffect(
    () => () => {
      marketUpdateRef.current?.abort();
      marketUpdateRef.current = null;
    },
    [],
  );

  const handleUpdateFromMarket = useCallback(
    async (
      installation: EndpointInstallation,
      currentDefinition: AnyEndpointDefinition,
      hasUnsavedChanges: boolean,
    ) => {
      if (installation.source_id === null) return;
      marketUpdateRef.current?.abort();
      const controller = new AbortController();
      marketUpdateRef.current = controller;
      setMarketUpdatePending(true);
      try {
        const detail = await API.getMarketEntry(installation.source_id, installation.slug, {
          signal: controller.signal,
        });
        if (!controller.signal.aborted) {
          setMarketUpdateTarget({ entry: detail.entry, currentDefinition, hasUnsavedChanges });
        }
      } catch (e) {
        if (!controller.signal.aborted) pushToast(errMsg(e), "error");
      } finally {
        if (marketUpdateRef.current === controller) {
          marketUpdateRef.current = null;
          setMarketUpdatePending(false);
        }
      }
    },
    [pushToast],
  );



  const handleCreateProvider = useCallback(
    (definition: EndpointDefinition, endpointKey: string) => {
      navigate(providerSettingsPath({ newCustom: { endpoint: endpointKey, baseUrl: definition.meta.hints?.base_url } }));
    },
    [navigate],
  );

  const handleNavigateToModel = useCallback(
    (reference: EndpointReference) => {
      navigate(providerSettingsPath({ custom: reference.provider_id, model: reference.model_id }));
    },
    [navigate],
  );

  const handleDiscardComfyui = useCallback(() => {
    setComfyuiDraft(null);
    setResetEpoch((n) => n + 1);
  }, []);

  if (loadError) {
    return (
      <div role="alert" className="flex flex-col items-start gap-3 p-6">
        <p className="text-sm font-medium text-warn">{t("common:load_failed")}</p>
        <p className="text-sm text-subtle-foreground">{loadError}</p>
        <Button variant="outline" size="sm" onClick={() => setReloadKey((k) => k + 1)}>
          {t("common:retry")}
        </Button>
      </div>
    );
  }

  if (loading) {
    return (
      <FileRowsSkeleton />
    );
  }

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col md:flex-row">
      <div className="flex min-h-0 max-md:shrink-0 max-md:items-center max-md:gap-2 max-md:p-2 md:flex-col">
        <Link href={marketSettingsPath("browse", { type: "endpoint" })} title={t("market_add_endpoint")}
          className={buttonVariants({ variant: "outline", size: "sm", className: "max-md:order-last max-md:size-[44px] md:mt-2 md:ml-2" })}>
          <Store aria-hidden /><span className="sr-only @5xl/page:not-sr-only">{t("market_add_endpoint")}</span>
        </Link>
        <SecondaryRail className="min-h-0 flex-1" label={t("ce_rail_label")} groups={railGroups} activeId={selectedKey} replace />
      </div>

      {selection ? (
        <EndpointDetail
          key={detailInstanceKey(selectedKey, selection, resetEpoch)}
          selection={selection}
          providers={providers}
          usages={(selectedKey && usagesByEndpoint.get(selectedKey)) || []}
          back={back}
          onSaved={(record) => refreshAfterWrite(record.key, true)}
          onDeleted={() => refreshAfterWrite(null, true)}
          onCopied={(record) => refreshAfterWrite(record.key)}
          onCreateProvider={handleCreateProvider}
          onNavigateToModel={handleNavigateToModel}
          onImport={() => {
            importSeq.current++;
            setImporting("new");
          }}
          onUpdateFromMarket={(installation, currentDefinition, hasUnsavedChanges) =>
            void handleUpdateFromMarket(installation, currentDefinition, hasUnsavedChanges)
          }
          marketUpdatePending={marketUpdatePending}
          onReimportComfyui={(definition) => setImporting({
            record: selectedRecord,
            definition,
          })}
          onDiscardComfyui={handleDiscardComfyui}
          share={
            submissions
              ? {
                  submission:
                    (selection.mode === "custom" || selection.mode === "comfyui"
                      ? submissions.get(selection.record.id)
                      : undefined) ?? null,
                  onSubmitted: (submission) => {
                    const id = submission.endpoint_id;
                    if (id !== null) setSubmissions((current) => new Map(current).set(id, submission));
                  },
                }
              : undefined
          }
        />
      ) : (
        <DetailPane>
          <p className="p-6 text-sm text-muted-foreground">{t("ce_select_endpoint")}</p>
        </DetailPane>
      )}

      {importing && (
        <EndpointImport
          reimport={importing === "new" ? undefined : importing}
          onCancel={() => setImporting(null)}
          onImport={importDefinition}
          onReview={(draft) => {
            setImporting(null);
            setComfyuiDraft({ ...draft, token: String(++draftSeq.current) });
            select(draft.record?.key ?? COMFYUI_DRAFT_KEY);
          }}
        />
      )}

      {marketUpdateTarget && (
        <MarketInstallDialog
          key={`${marketUpdateTarget.entry.source_id}/${marketUpdateTarget.entry.slug}`}
          entry={marketUpdateTarget.entry}
          currentEndpointDefinition={marketUpdateTarget.currentDefinition}
          hasUnsavedEndpointChanges={marketUpdateTarget.hasUnsavedChanges}
          onClose={() => setMarketUpdateTarget(null)}
          onInstallationChange={(installation) => {
            setComfyuiDraft((current) =>
              current?.record?.id === marketUpdateTarget.entry.installation?.endpoint_id ? null : current,
            );
            if (installation === null) refreshAfterWrite(null);
            else voidCall(reload());
          }}
        />
      )}
    </div>
  );
}
