import { memo, Suspense, useCallback, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { Input } from "@/components/ui/input";
import { useTranslation } from "react-i18next";
import { Library, Plus } from "lucide-react";
import { cn } from "cn";
import { API } from "@/api";
import { lazyNamed } from "@/utils/lazy-component";
import { ASSET_SHEET_TYPE_ICON, assetGrid } from "./model/asset-type-icons";
import { AssetDetailInspector } from "./AssetDetailInspector";
import { AssetCreateForm } from "./dialogs/AssetCreateForm";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { hasActiveAssetName } from "./model/assetBusyGuard";
import { supportsDerivatives, toGalleryAsset, type GalleryAsset, type GalleryAssetSource } from "./model/gallery-model";
import { useCanvasAgentMarkers, type AgentMarker } from "../agent/useCanvasAgentMarkers";
import { AssetCard } from "./AssetCard";
import { useAssetSheetStatus } from "./model/useAssetSheetStatus";
import { AssetCatalogSkeleton, AssetInspectorSkeleton, AssetRowsSkeleton } from "../shared/StudioSkeleton";
import { refreshAfterWrite } from "@/actions/refreshAfterWrite";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { EditUnitRetentionContext } from "@/components/shared/edit-unit/edit-unit-retention";
import { RetainedEditUnit } from "@/components/shared/edit-unit/RetainedEditUnit";
import { Button } from "@/components/ui/button";
import { useAppStore } from "@/stores/app-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useActiveResourceIds } from "@/stores/tasks-store";
import type { AssetSheetStatusRow, AssetSheetType, GenerationEstimateRequest, ProjectData } from "@/types";
import { assetColor } from "@/utils/asset-colors";
import { errMsg } from "@/utils/async";
import { splitDerivativeReference } from "@/utils/reference-mentions";
import { useStudio, useStudioProject } from "../studio-context";
import { parseStudioLocation, STUDIO_ASSET_TYPES } from "../studio-location";
import { useStudioScrollMemory, useStudioStore } from "../studio-store";
import { useReceiptAction } from "../useBatchReceipt";
import { useGenerationEstimate } from "@/hooks/useGenerationEstimate";
import { AssetFilter } from "./AssetFilter";
import { AssetHeroBanner } from "./AssetHeroBanner";

const AssetPickerModal = lazyNamed(() => import("./dialogs/AssetPickerModal"), "AssetPickerModal");

const PROGRESSIVE_THRESHOLD = 48;
const PROGRESSIVE_BATCH_SIZE = 24;
const PROGRESSIVE_ROOT_MARGIN = "0px 0px 480px 0px";

const ASSET_INTRINSIC_CLASS: Record<AssetSheetType, string> = {
  character: "[content-visibility:auto] [contain-intrinsic-size:auto_22rem]",
  scene: "[content-visibility:auto] [contain-intrinsic-size:auto_16rem]",
  prop: "[content-visibility:auto] [contain-intrinsic-size:auto_19rem]",
  product: "[content-visibility:auto] [contain-intrinsic-size:auto_19rem]",
};

interface IndexedGalleryAsset {
  asset: GalleryAsset;
  lowerName: string;
}

function assetsOf(project: ProjectData, type: AssetSheetType): Record<string, GalleryAssetSource> {
  return project[`${type}s`] ?? {};
}

function groupItems(
  indexed: readonly IndexedGalleryAsset[],
  type: AssetSheetType,
  rows: Map<string, AssetSheetStatusRow>,
  episode: number | null,
  query: string,
  status: string,
) {
  const featured: GalleryAsset[] = [];
  const other: GalleryAsset[] = [];
  for (const { asset, lowerName } of indexed) {
    if (query && !lowerName.includes(query)) continue;
    const row = rows.get(`${type}/${asset.name}`);
    if (status && row?.status !== status) continue;
    const appears = episode !== null && row?.appearances?.some(a => a.episode_id === episode);
    (appears ? featured : other).push(asset);
  }
  return featured.length ? [...featured, ...other] : other;
}

const AssetGroup = memo(function AssetGroup({
  type,
  project,
  projectName,
  rows,
  agentMarkers,
  selected,
  episode,
  items,
  filtered,
  windowKey,
  isCurrent,
  createReceiptAction,
  onSelect,
}: {
  agentMarkers: ReadonlyMap<string, AgentMarker>;
  onSelect: (type: AssetSheetType, name: string) => void;
  isCurrent: () => boolean;
  createReceiptAction: () => ReturnType<ReturnType<typeof useReceiptAction>> | undefined;
  episode: number | null;
  items: readonly GalleryAsset[];
  filtered: boolean;
  windowKey: string;
  type: AssetSheetType;
  project: ProjectData;
  projectName: string;
  rows: Map<string, AssetSheetStatusRow>;
  selected?: string;
}) {
  const { t } = useTranslation(["assets", "dashboard"]);
  const active = useActiveResourceIds(type, projectName);
  const confirmLeave = useConfirmLeave();
  const [modal, setModal] = useState<"new" | "library" | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const sentinelRef = useRef<HTMLDivElement>(null);
  const progressive = typeof IntersectionObserver !== "undefined" && items.length > PROGRESSIVE_THRESHOLD;
  const [limitState, setLimitState] = useState({ key: windowKey, count: PROGRESSIVE_BATCH_SIZE });
  const visibleCount = progressive
    ? Math.min(items.length, limitState.key === windowKey ? limitState.count : PROGRESSIVE_BATCH_SIZE)
    : items.length;
  const hasMore = progressive && visibleCount < items.length;

  useEffect(() => {
    const node = sentinelRef.current;
    if (!hasMore || !node || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries.some((entry) => entry.isIntersecting)) return;
        setLimitState((prev) => ({
          key: windowKey,
          count: Math.min(
            items.length,
            (prev.key === windowKey ? prev.count : PROGRESSIVE_BATCH_SIZE) + PROGRESSIVE_BATCH_SIZE,
          ),
        }));
      },
      { rootMargin: PROGRESSIVE_ROOT_MARGIN },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [hasMore, items.length, visibleCount, windowKey]);

  const visibleItems = useMemo(() => {
    if (!hasMore) return items;
    const slice = items.slice(0, visibleCount);
    if (!selected) return slice;
    const selectedIndex = items.findIndex((item) => item.name === selected);
    return selectedIndex >= visibleCount ? [...slice, items[selectedIndex]!] : slice;
  }, [hasMore, items, selected, visibleCount]);

  const closeCreate = () => confirmLeave(() => setModal(null));
  const Icon = ASSET_SHEET_TYPE_ICON[type];
  const importAssets = async (ids: string[]) => {
    if (submitting) return;
    const title = project.title || projectName;
    const action = createReceiptAction();
    setSubmitting(true);
    setModal(null);
    try {
      const { succeeded, skipped, failed } = await API.applyAssetsToProject({
        asset_ids: ids, target_project: projectName, conflict_policy: "skip",
      });
      const inProject = () => useProjectsStore.getState().currentProjectName === projectName;
      let scriptCancelledAfterCommit = false;
      const refresh = (succeeded.length || skipped.length) && inProject()
        ? await refreshAfterWrite(projectName, t, {
          onScriptCancelledAfterCommit: () => { scriptCancelledAfterCommit = true; },
        }) : null;
      const issues = [
        ...skipped.map(({ name }) => t("apply_skipped", { name, project: title })),
        ...failed.map(({ id, reason }) => t("import_item_failed", {
          position: ids.indexOf(id) + 1, id, reason: t([`apply_failed_${reason}`, "apply_failed_generic"]),
        })),
      ];
      const app = useAppStore.getState();
      if (isCurrent()) {
        if (issues.length) app.pushNotification(issues.join("\n"), failed.length ? "warning" : "info");
        return;
      }
      const stale = refresh === "failed" || (refresh === "cancelled" && !scriptCancelledAfterCommit && inProject());
      const results = stale ? [t("common:write_refresh_failed")] : succeeded.map(({ name }) => t("apply_success", { name, project: title }));
      // 刷新失败时 refreshAfterWrite 已提示，铃铛仍保留明细及返回入口。
      app.pushNotification([`${projectName} · ${t("sheet_project")}`, ...results, ...issues].join("\n"),
        stale || failed.length ? "warning" : "info", { action, silent: refresh === "failed" });
    } catch (error) {
      const app = useAppStore.getState();
      if (isCurrent()) app.pushToast(errMsg(error), "error");
      else app.pushNotification(`${projectName} · ${t("apply_failed", { message: errMsg(error) })}`, "error", { action });
    } finally {
      setSubmitting(false);
    }
  };
  const title = t(`dashboard:studio_agent_ref_type_${type}`);
  const itemClass = cn("min-w-0 max-md:only:col-span-full max-md:only:max-w-none", ASSET_INTRINSIC_CLASS[type]);
  return (
    <section aria-label={title} className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <Icon className={cn("size-4", assetColor(type).textClass)} aria-hidden />
        <h3 className="min-w-fit flex-1 truncate text-base font-semibold">{title}
          <span className="ml-2 text-sm font-normal text-muted-foreground tabular-nums">{items.length}</span>
        </h3>
        {type !== "product" &&
          <Button variant="ghost" size="sm" disabled={submitting}
            onPointerEnter={AssetPickerModal.preload} onFocus={AssetPickerModal.preload}
            onClick={() => confirmLeave(() => setModal("library"))}><Library aria-hidden />{t("from_library")}</Button>}
        <Button variant="outline" size="sm" disabled={submitting} onClick={() => confirmLeave(() => setModal("new"))}>
          <Plus aria-hidden />{t(`gallery_add.${type}`)}
        </Button>
      </div>
      {!items.length && <p className="border-l-2 border-border pl-3 text-sm text-muted-foreground">
        {filtered ? t("gallery_no_match") : t(`gallery_empty_title.${type}`)}
      </p>}
      <ul className={assetGrid[type]}>
        {visibleItems.map(asset => <li key={asset.name} className={itemClass}>
          <AssetCard agentStatus={agentMarkers.get(`${type}/${asset.name}`)} asset={asset} project={projectName} episode={episode} row={rows.get(`${type}/${asset.name}`)}
            generating={hasActiveAssetName(active, asset.name)} selected={asset.name === selected} onSelect={onSelect} />
        </li>)}
      </ul>
      {hasMore && <div ref={sentinelRef} aria-hidden className="h-1 w-full" />}
      <Dialog open={modal === "new"} onOpenChange={(open) => { if (!open && !submitting) closeCreate(); }}>
        <DialogContent>
          <AssetCreateForm projectName={projectName} assetType={type} onCancel={closeCreate}
            onCreated={(name) => { setModal(null); onSelect(type, name); }} onSubmittingChange={setSubmitting} />
        </DialogContent>
      </Dialog>
      {modal === "library" && type !== "product" && (
        <Suspense fallback={<Dialog open onOpenChange={() => setModal(null)}>
          <DialogContent size="xl"><DialogTitle>{t(`picker_title_${type}`)}</DialogTitle><AssetRowsSkeleton /></DialogContent>
        </Dialog>}>
          <AssetPickerModal type={type} existingNames={new Set(Object.keys(assetsOf(project, type)))}
            onClose={() => setModal(null)} onImport={(ids) => void importAssets(ids)} />
        </Suspense>
      )}
    </section>
  );
});

export function AssetStage({ children }: { children: (catalog: ReactNode, inspector: ReactNode) => ReactNode }) {
  const { t } = useTranslation(["assets", "dashboard"]);
  const studio = useStudio();
  const agentMarkers = useCanvasAgentMarkers();
  const receiptAction = useReceiptAction();
  const { location, go } = studio;
  const projectName = location.project;
  const mountedStudioRef = useRef<typeof studio | null>(null);
  const receiptActionRef = useRef(receiptAction);
  useLayoutEffect(() => {
    mountedStudioRef.current = studio;
    receiptActionRef.current = receiptAction;
    return () => { mountedStudioRef.current = null; };
  }, [studio, receiptAction]);
  const project = useStudioProject();
  const isCurrent = useCallback(
    () => mountedStudioRef.current?.location.project === projectName,
    [projectName],
  );
  const createReceiptAction = useCallback(() => {
    const current = mountedStudioRef.current;
    return current ? receiptActionRef.current(current.location) : undefined;
  }, []);
  const selectCard = useCallback((type: AssetSheetType, name: string) => {
    const current = mountedStudioRef.current;
    if (!current) return;
    const { location, go, layout } = current;
    const selection = location.selection;
    if (layout.inspector === "drawer" && selection?.kind === "asset" && selection.asset_type === type && selection.asset_id === name) {
      useStudioStore.getState().setInspectorDrawerOpen(true);
    }
    go({ ...location, selection: { kind: "asset", asset_type: type, asset_id: name } });
  }, []);
  const { rows, loaded, retry } = useAssetSheetStatus(location.project, true, "appearances");
  const byId = useMemo(() => new Map(rows.map((row) => [row.unit_id, row])), [rows]);
  const [scope, setScope] = useState<number | null>(null);
  const episode = project?.episodes.find(e => e.episode === scope)?.episode ?? null;
  const request = useMemo<GenerationEstimateRequest>(() => episode === null
    ? { action: "asset", scope: "batch" }
    : { action: "asset", scope: "batch", episode_id: episode }, [episode]);
  const quote = useGenerationEstimate(request, location.project);
  const [shownProject, setShownProject] = useState<string>();
  const ready = project && (loaded || retry) && quote?.status !== "loading";
  if (ready && shownProject !== location.project) setShownProject(location.project);
  const [category, setCategory] = useState<AssetSheetType | "all">("all");
  const [status, setStatus] = useState("");
  const [query, setQuery] = useState("");
  const deferredQuery = useDeferredValue(query);
  const scroll = useStudioScrollMemory<HTMLDivElement>(project && shownProject === location.project ? "assets.grid" : null);
  const search = deferredQuery.trim().toLocaleLowerCase();
  const indexedByType = useMemo(() => {
    const map: Record<AssetSheetType, IndexedGalleryAsset[]> = {
      character: [], scene: [], prop: [], product: [],
    };
    if (!project) return map;
    for (const kind of STUDIO_ASSET_TYPES) {
      map[kind] = Object.entries(assetsOf(project, kind)).map(([name, value]) => ({
        asset: toGalleryAsset(kind, name, value),
        lowerName: name.toLocaleLowerCase(),
      }));
    }
    return map;
  }, [project]);
  const { types, groups } = useMemo(() => {
    const types = STUDIO_ASSET_TYPES.filter(kind => kind !== "product" || project?.content_mode === "ad" || !!Object.keys(project?.products ?? {}).length);
    const groups = project ? types.filter(kind => category === "all" || kind === category)
      .map(kind => ({ kind, items: groupItems(indexedByType[kind], kind, byId, episode, search, status) })) : [];
    return { types, groups };
  }, [project, indexedByType, byId, episode, category, search, status]);
  const windowKey = `${projectName}\0${category}\0${episode ?? ""}\0${status}\0${search}`;
  const desktop = studio.layout.mode === "columns" && studio.layout.inspector !== "drawer";
  const firstVisible = groups.find(group => group.items.length)?.items[0];
  // 默认详情不写入地址。编辑期间固定当前资产，避免筛选、出场顺序刷新或收窄窗口丢失草稿。
  const [pinned, setPinned] = useState<GalleryAsset>();
  const preview = pinned ?? (desktop ? firstVisible : undefined);
  const retention = useMemo(() => ({
    protect: (_key: string, dirty: boolean) => setPinned(dirty ? preview : undefined),
  }), [preview]);
  const selected = location.selection?.kind === "asset" ? location.selection : preview && {
    kind: "asset" as const, asset_type: preview.type, asset_id: preview.name,
  };
  const type = selected?.asset_type ?? "character";
  const [owner, derivative] = splitDerivativeReference(selected?.asset_id ?? "");
  const generating = useActiveResourceIds(type, location.project);
  const heroBanner = useMemo(
    () => <AssetHeroBanner loaded={loaded} quote={quote} project={projectName} episode={episode} onEpisode={setScope} rows={rows} />,
    [loaded, quote, projectName, episode, rows],
  );
  const categoryOptions = useMemo(() => [
    { value: "all" as const, label: t("all_types") },
    ...types.map(kind => ({
      value: kind, label: t(`dashboard:studio_agent_ref_type_${kind}`), meta: indexedByType[kind].length,
    })),
  ], [indexedByType, t, types]);
  const statusItems = useMemo(() => [
    { value: "", label: t("sheet_filter_all") },
    { value: "missing", label: t("sheet_filter_pending") },
    { value: "stale", label: t("sheet_filter_stale") },
    { value: "current", label: t("gallery_marker.current") },
    { value: "blocked", label: t("gallery_marker.blocked") },
  ], [t]);
  if (!project || shownProject !== location.project) return children(<AssetCatalogSkeleton />, <div className="p-3"><AssetInspectorSkeleton /></div>);
  const assets = assetsOf(project, type);
  const asset = Object.hasOwn(assets, owner) ? assets[owner] : undefined;
  const select = (name: string) => go({ ...location, selection: { kind: "asset", asset_type: type, asset_id: name } }, { replace: true });
  const selectDerivative = (next: string | null, ifSelected?: string) => {
    const current = mountedStudioRef.current;
    const asset = current?.location.selection ?? selected;
    if (!current || current.location.project !== location.project || asset?.kind !== "asset" || asset.asset_type !== type || !supportsDerivatives(type)) return;
    if (ifSelected && asset.asset_id !== `${owner}/${ifSelected}`) return;
    current.go({ ...current.location, selection: { ...asset, asset_id: next ? `${owner}/${next}` : owner } }, { replace: true });
  };
  const allowNavigation = (to: string, sameOwner = false) => {
    const url = new URL(to, window.location.href);
    const next = parseStudioLocation(url.pathname, url.search);
    return next?.project === location.project && next.view === "assets" && next.selection?.kind === "asset" &&
      next.selection.asset_type === type && (sameOwner ? splitDerivativeReference(next.selection.asset_id)[0] === owner : next.selection.asset_id === selected?.asset_id);
  };
  const catalog = (
    <div ref={scroll} className="relative min-h-0 flex-1 space-y-5 overflow-y-auto p-5 max-md:p-3">
      {retry && <div role="alert" className="flex items-center gap-2 text-sm">
        {t("common:load_failed")}<Button size="sm" variant="outline" onClick={retry}>{t("retry")}</Button>
      </div>}
      {heroBanner}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="max-w-full overflow-x-auto">
          <SegmentedControl<AssetSheetType | "all"> label={t("library_tabs_label")} value={category} onChange={setCategory}
            options={categoryOptions} />
        </div>
        <div className="flex min-w-0 items-center gap-2 max-md:w-full max-md:flex-wrap">
          <div className="max-w-40 shrink-0">
            <AssetFilter label={t("sheet_filter_label")} value={status} onChange={setStatus} items={statusItems} />
          </div>
          <Input type="search" value={query} aria-label={t("search_label")} placeholder={t("search_placeholder")}
            className="w-48 max-w-full max-md:min-w-32 max-md:flex-1" onChange={event => setQuery(event.target.value)} />
        </div>
      </div>
      {groups.map(({ kind, items }) => (
        <AssetGroup key={kind} agentMarkers={agentMarkers} type={kind} project={project} projectName={projectName} rows={byId} episode={episode} items={items} filtered={!!(search || status)}
          windowKey={windowKey} isCurrent={isCurrent} createReceiptAction={createReceiptAction} onSelect={selectCard}
          selected={selected?.asset_type === kind ? owner : undefined} />
      ))}
    </div>
  );
  if (!selected) return children(catalog, <p className="p-5 text-sm text-muted-foreground">
    {t(firstVisible ? "inspector_select" : search || status ? "gallery_no_match" : "inspector_empty")}
  </p>);
  return children(catalog, (
    <EditUnitRetentionContext.Provider value={retention}>
      <RetainedEditUnit identity={asset ? `${type}/${owner}` : ""} value={asset} message={t("editor_asset_removed")}>
        {(shown) => shown ? (
          <AssetDetailInspector key={`${type}/${owner}`} projectName={location.project} assetType={type} asset={shown}
            name={owner} onRenamed={(_, next) => select(next)}
            batchAvailable={quote?.status === "ready" && quote.estimate.targets.length > 0}
            sheetStatus={byId.get(`${type}/${owner}`)}
            generating={hasActiveAssetName(generating, owner)}
            studio={{ byId, derivative, allowNavigation, selectDerivative }} />
        ) : <p className="p-5 text-sm text-muted-foreground">{t("sheet_removed")}</p>}
      </RetainedEditUnit>
    </EditUnitRetentionContext.Provider>
  ));
}
