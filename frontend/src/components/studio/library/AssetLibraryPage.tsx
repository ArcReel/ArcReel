import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useLocation, useSearch } from "wouter";
import { useTranslation } from "react-i18next";
import { Plus, Search } from "lucide-react";
import { ApplyToProjectDialog } from "./ApplyToProjectDialog";
import { AssetCard, type AssetCardAction } from "./AssetCard";
import { AssetCreateDialog } from "./AssetCreateDialog";
import { LibraryInspector, type LibraryInspectorMode } from "./LibraryInspector";
import { ASSET_TYPE_ICON, ASSET_TYPES, assetGrid } from "../assets/model/asset-type-icons";
import { DeleteAssetDialog } from "./DeleteAssetDialog";
import { LoadMoreSentinel } from "../assets/LoadMoreSentinel";
import { useAssetPages, type AssetPages } from "../assets/model/useAssetPages";
import { GlobalTopBar } from "../shared/GlobalTopBar";
import { AssetGridSkeleton } from "../shared/StudioSkeleton";
import { useConfirmLeave } from "@/components/shared/edit-unit/LeaveGuard";
import { Button } from "@/components/ui/button";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group";
import { SegmentedControl } from "@/components/ui/segmented-control";
import { useDebouncedValue } from "@/hooks/useDebouncedValue";
import type { Asset, AssetType } from "@/types/assets/asset";

function isAssetType(value: string | null): value is AssetType {
  return value === "character" || value === "scene" || value === "prop";
}

export function AssetLibraryPage() {
  const { t } = useTranslation("assets");
  const confirmLeave = useConfirmLeave();
  const [pathname, navigate] = useLocation();
  const search = useSearch();

  const params = useMemo(() => new URLSearchParams(search), [search]);
  const tabParam = params.get("tab");
  const activeTab: AssetType = isAssetType(tabParam) ? tabParam : "character";
  const urlQ = params.get("q") ?? "";

  const writeQuery = useCallback(
    (patch: { tab?: AssetType; q?: string }) => {
      const next = new URLSearchParams(search);
      if (patch.tab !== undefined) {
        if (patch.tab === "character") next.delete("tab");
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
  const pages = useAssetPages({ type: activeTab, q: searchTerm });
  const { add, update, remove } = pages;

  const [detail, setDetail] = useState<{ id: string; mode: LibraryInspectorMode } | null>(null);
  const [creatingType, setCreatingType] = useState<AssetType | null>(null);
  const [applyTarget, setApplyTarget] = useState<Asset | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<Asset | null>(null);
  const detailAsset = detail ? (pages.items.find((asset) => asset.id === detail.id) ?? null) : null;
  if (detail && detailAsset === null) setDetail(null);

  const handleCardAction = useCallback((action: AssetCardAction, asset: Asset) => {
    confirmLeave(() => {
      if (action === "open" || action === "edit") setDetail({ id: asset.id, mode: action === "open" ? "view" : "edit" });
      else if (action === "apply") setApplyTarget(asset);
      else setDeleteTarget(asset);
    });
  }, [confirmLeave]);

  const createButton = (
    <Button onClick={() => confirmLeave(() => setCreatingType(activeTab))}>
      <Plus aria-hidden data-icon="inline-start" />
      {t("add_asset")}
    </Button>
  );

  return (
    <div className="surface-canvas flex h-dvh flex-col gap-2 overflow-hidden p-2 text-foreground">
      <GlobalTopBar />
      <div className="relative flex min-h-0 flex-1 gap-2">
        <main className="surface-island min-w-0 flex-1 overflow-y-auto">
          <div className="mx-auto max-w-7xl space-y-6 p-5 md:p-7">
            <header className="flex flex-wrap items-center gap-3">
              <div className="mr-auto">
                <h1 className="text-xl font-semibold">{t("library_title")}</h1>
                <p className="mt-1 text-sm text-muted-foreground">{t("library_subtitle")}</p>
              </div>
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
              <SegmentedControl<AssetType> value={activeTab} onChange={tab => writeQuery({ tab })} label={t("library_tabs_label")}
                options={ASSET_TYPES.map(type => ({ value: type, label: t(`type.${type}`), meta: pages.counts?.[type] }))} />
            </div>
            <LibraryPanel type={activeTab} pages={pages} searchTerm={searchTerm} createButton={createButton}
              onCardAction={handleCardAction} selected={detailAsset?.id} />
          </div>
        </main>
        {detailAsset && <LibraryInspector key={detailAsset.id}
          asset={detailAsset}
          mode={detail?.mode ?? "view"}
          onModeChange={(mode) => setDetail((prev) => (prev ? { ...prev, mode } : prev))}
          onClose={() => setDetail(null)}
          onApply={setApplyTarget}
          onDelete={setDeleteTarget}
          onChanged={update}
        />}
        <AssetCreateDialog type={creatingType} onClose={() => setCreatingType(null)} onCreated={add} />
        <ApplyToProjectDialog asset={applyTarget} onClose={() => setApplyTarget(null)} />
        <DeleteAssetDialog asset={deleteTarget} onClose={() => setDeleteTarget(null)} onDeleted={remove} />
      </div>
    </div>
  );
}

function LibraryPanel({
  type,
  pages,
  searchTerm,
  createButton,
  onCardAction, selected,
}: {
  selected?: string;
  type: AssetType;
  pages: AssetPages;
  searchTerm: string;
  createButton: ReactNode;
  onCardAction: (action: AssetCardAction, asset: Asset) => void;
}) {
  const { t } = useTranslation("assets");
  const Icon = ASSET_TYPE_ICON[type];

  if (pages.loading) return <AssetGridSkeleton type={type} />;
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
  if (pages.items.length === 0) {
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
        {createButton}
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-4">
      <ul className={assetGrid[type]}>
        {pages.items.map((asset) => (
          <li key={asset.id} className="flex min-w-0">
            <AssetCard asset={asset} selected={selected === asset.id} onAction={onCardAction} />
          </li>
        ))}
      </ul>
      <LoadMoreSentinel
        hasMore={pages.hasMore}
        loading={pages.loadingMore}
        error={pages.moreError}
        itemCount={pages.items.length}
        onReach={pages.loadMore}
        onRetry={pages.retry}
      />
    </div>
  );
}
