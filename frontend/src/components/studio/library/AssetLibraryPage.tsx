import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import { useLocation, useSearch } from "wouter";
import { useTranslation } from "react-i18next";
import { Plus, Search, Shapes } from "lucide-react";
import { cn } from "cn";
import { assetColor } from "@/utils/asset-colors";
import { API } from "@/api";
import { ApplyToProjectDialog } from "./ApplyToProjectDialog";
import { AssetCard, type AssetCardAction } from "./AssetCard";
import { AssetCreateDialog } from "./AssetCreateDialog";
import { LibraryInspector } from "./LibraryInspector";
import { ASSET_TYPE_ICON, ASSET_TYPES, assetGrid } from "../assets/model/asset-type-icons";
import { DeleteAssetDialog } from "./DeleteAssetDialog";
import { LoadMoreSentinel } from "../assets/LoadMoreSentinel";
import { useAssetPages, type AssetPages } from "../assets/model/useAssetPages";
import { useInspectorPresence } from "../shared/useInspectorPresence";
import { LibraryGridSkeleton } from "../shared/StudioSkeleton";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import type { Asset, AssetType } from "@/types/assets/asset";

type Category = AssetType | "all";

function isAssetType(value: string | null): value is AssetType {
  return value === "character" || value === "scene" || value === "prop";
}

// 首屏优先解码，较慢的图片不能阻止分类切换。
const EAGER_CARDS = 12;

function useLibraryGrid(type: Category, q: string, { items, loading, error }: AssetPages) {
  const [cache, setCache] = useState<{
    q: string;
    last: Category;
    byType: Partial<Record<Category, Asset[]>>;
  }>({ q, last: type, byType: {} });
  const byType = cache.q === q ? cache.byType : {};
  const cached = byType[type];
  const previous = byType[cache.last];
  const switching = !cached && !!previous?.length && !error;
  const preparing = switching && !loading && items.length > 0;

  useEffect(() => {
    if (!preparing) return;
    const images = items.slice(0, EAGER_CARDS).flatMap((asset) => {
      const src = API.getGlobalAssetUrl(asset.image_path, asset.updated_at);
      if (!src) return [];
      const image = new Image();
      image.src = src;
      return [image.decode?.()];
    });
    let active = true;
    const reveal = () => {
      if (!active) return;
      active = false;
      setCache((prev) => ({ q, last: type, byType: { ...prev.byType, [type]: items } }));
    };
    const timeout = window.setTimeout(reveal, 200);
    void Promise.allSettled(images).then(reveal);
    return () => {
      active = false;
      window.clearTimeout(timeout);
    };
  }, [items, preparing, q, type]);

  if (!loading && !error && !preparing && (cached !== items || cache.last !== type)) {
    setCache({ q, last: type, byType: { ...byType, [type]: items } });
  }
  if (switching && (loading || preparing)) return { type: cache.last, items: previous };
  return { type, items: loading ? cached : items };
}

export function AssetLibraryPage({ leading }: { leading?: ReactNode }) {
  const { t } = useTranslation("assets");
  const confirmLeave = useConfirmLeave();
  const [pathname, navigate] = useLocation();
  const search = useSearch();

  const params = useMemo(() => new URLSearchParams(search), [search]);
  const tabParam = params.get("tab");
  const activeTab: Category = isAssetType(tabParam) ? tabParam : "all";
  const urlQ = params.get("q") ?? "";

  const writeQuery = useCallback(
    (patch: { tab?: Category; q?: string }) => {
      const next = new URLSearchParams(search);
      if (patch.tab !== undefined) {
        if (patch.tab === "all") next.delete("tab");
        else next.set("tab", patch.tab);
      }
      if (patch.q !== undefined) {
        if (patch.q) next.set("q", patch.q);
        else next.delete("q");
      }
      const qs = next.toString();
      navigate(qs ? `${pathname}?${qs}` : pathname, { replace: true });
    },
    [navigate, pathname, search],
  );

  const [input, setInput] = useState({ urlQ, value: urlQ });
  if (input.urlQ !== urlQ) setInput({ urlQ, value: urlQ });
  const q = input.urlQ === urlQ ? input.value : urlQ;
  const debounced = useDebouncedValue(input, 250);
  useEffect(() => {
    if (debounced.urlQ !== urlQ || debounced.value !== q || urlQ === debounced.value) return;
    writeQuery({ q: debounced.value });
  }, [debounced, q, urlQ, writeQuery]);

  const searchTerm = urlQ.trim();
  const pages = useAssetPages({ type: activeTab === "all" ? undefined : activeTab, q: searchTerm });
  const { add, update, remove } = pages;
  const grid = useLibraryGrid(activeTab, searchTerm, pages);

  const [detail, setDetail] = useState<Asset | null>(null);
  const [creatingType, setCreatingType] = useState<Category | null>(null);
  const [applyTarget, setApplyTarget] = useState<Asset | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<Asset | null>(null);
  // 后台刷新只返回首页，未出现在该页的资产仍可能有未保存的编辑。
  const detailAsset = detail && (grid.items?.find((asset) => asset.id === detail.id) ?? detail);
  if (detailAsset !== detail) setDetail(detailAsset);
  const { panel, shown, closing } = useInspectorPresence<Asset, HTMLDivElement>(detailAsset);
  const handleChanged = useCallback((saved: Asset) => {
    update(saved);
    setDetail(current => current?.id === saved.id ? saved : current);
  }, [update]);

  const handleCardAction = useCallback((action: AssetCardAction, asset: Asset) => {
    confirmLeave(() => {
      if (action === "open" || action === "edit") setDetail(asset);
      else if (action === "apply") setApplyTarget(asset);
      else setDeleteTarget(asset);
    });
  }, [confirmLeave]);

  const createButton = (
    <Button variant={detailAsset ? "outline" : "default"} onClick={() => confirmLeave(() => setCreatingType(activeTab))}>
      <Plus aria-hidden data-icon="inline-start" />
      {t("add_asset")}
    </Button>
  );

  return (
    <div className="relative flex min-h-0 flex-1 text-foreground">
      <main className="surface-island min-w-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-7xl space-y-6 p-5 md:p-7">
          <header className="flex flex-wrap items-center gap-3">
            {leading}
            <h1 className="mr-auto text-xl font-semibold">{t("library_title")}</h1>
            <InputGroup className="w-56">
              <InputGroupAddon>
                <Search aria-hidden />
              </InputGroupAddon>
              <InputGroupInput
                type="search"
                aria-label={t("search_label")}
                placeholder={t("search_placeholder")}
                value={q}
                onChange={(event) => setInput({ urlQ, value: event.target.value })}
              />
            </InputGroup>
            {createButton}
          </header>
          <div className="overflow-x-auto">
            <SegmentedControl<Category> value={activeTab} onChange={tab => writeQuery({ tab })} label={t("library_tabs_label")}
              options={[{ value: "all", label: t("all_types") }, ...ASSET_TYPES.map(type => ({
                value: type, label: t(`type.${type}`), meta: pages.counts?.[type],
              }))]} />
          </div>
          <LibraryPanel type={grid.type} items={grid.items} pending={grid.type !== activeTab} pages={pages} searchTerm={searchTerm}
            onCardAction={handleCardAction} selected={detailAsset?.id} />
        </div>
      </main>
      {shown && <div ref={panel} className="sg-inspector-slide absolute inset-y-2 right-2 z-10 flex w-[25rem] max-w-[calc(100%-1rem)] md:top-20"
        inert={closing} aria-hidden={closing || undefined} data-closing={closing || undefined}>
        <LibraryInspector key={shown.id}
          asset={shown}
          closing={closing}
          onClose={() => setDetail(null)}
          onApply={setApplyTarget}
          onDelete={setDeleteTarget}
          onChanged={handleChanged}
        />
      </div>}
      <AssetCreateDialog type={creatingType} onClose={() => setCreatingType(null)} onCreated={add} />
      <ApplyToProjectDialog asset={applyTarget} onClose={() => setApplyTarget(null)} />
      <DeleteAssetDialog asset={deleteTarget} onClose={() => setDeleteTarget(null)} onDeleted={asset => {
        remove(asset);
        setDetail(current => current?.id === asset.id ? null : current);
      }} />
    </div>
  );
}

function LibraryPanel({
  type, items, pending,
  pages,
  searchTerm,
  onCardAction, selected,
}: {
  selected?: string;
  type: Category;
  items: Asset[] | undefined;
  pending: boolean;
  pages: AssetPages;
  searchTerm: string;
  onCardAction: (action: AssetCardAction, asset: Asset) => void;
}) {
  const { t } = useTranslation("assets");
  const Icon = type === "all" ? Shapes : ASSET_TYPE_ICON[type];

  if (!items) return <LibraryGridSkeleton type={type} />;
  if (pages.error) {
    return (
      <div className="flex flex-col items-center gap-3 py-24 text-center">
        <p role="alert" className="text-sm text-destructive">
          {t("library_load_failed", { message: pages.error })}
        </p>
        <Button variant="outline" onClick={pages.retry}>
          {t("retry")}
        </Button>
      </div>
    );
  }
  if (items.length === 0) {
    return searchTerm ? (
      <p className="py-24 text-center text-sm text-muted-foreground">
        {t("library_no_match", { type: t(`type.${type}`), query: searchTerm })}
      </p>
    ) : (
      <div className="flex flex-col items-center gap-3 rounded-lg border border-dashed border-border py-20 text-center">
        <span className="flex size-10 items-center justify-center rounded-full bg-primary/15 text-primary">
          <Icon aria-hidden className="size-5" />
        </span>
        <p className="text-base font-medium">{t(`library_empty_${type}`)}</p>
        <p className="max-w-sm text-sm text-muted-foreground">{t("library_empty_hint")}</p>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-4" inert={pending} aria-busy={pending || pages.loading}>
      {ASSET_TYPES.map(kind => {
        const group = items.filter(item => item.type === kind);
        if (!group.length) return null;
        const GroupIcon = ASSET_TYPE_ICON[kind];
        const label = t(`type.${kind}`);
        return (
          <section key={kind} aria-label={label} className="space-y-2">
            {type === "all" && <h2 className="flex items-center gap-2 text-base font-semibold">
              <GroupIcon aria-hidden className={cn("size-4", assetColor(kind).textClass)} />{label}
              <span className="text-sm font-normal text-muted-foreground tabular-nums">{pages.counts?.[kind]}</span>
            </h2>}
            <ul className={assetGrid[kind]}>
              {group.map((asset, index) => (
                <li key={asset.id} className="flex min-w-0">
                  <AssetCard asset={asset} eager={index < EAGER_CARDS} selected={selected === asset.id} onAction={onCardAction} />
                </li>
              ))}
            </ul>
          </section>
        );
      })}
      <LoadMoreSentinel
        hasMore={!pending && pages.hasMore}
        loading={pages.loadingMore}
        error={pages.moreError}
        itemCount={items.length}
        onReach={pages.loadMore}
        onRetry={pages.retry}
      />
    </div>
  );
}
