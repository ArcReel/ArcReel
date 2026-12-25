import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { API } from "@/api";
import { useAuthStore } from "@/stores/auth-store";
import { assetPagesCache } from "../../navigation-cache";
import { errMsg } from "@/utils/async";
import type { Asset, AssetListPage, AssetType } from "@/types/assets/asset";

export const ASSET_PAGE_SIZE = 60;

interface AssetQuery {
  type?: AssetType;
  q: string;
}

interface PagesState {
  key: string;
  refreshing: boolean;
  query: AssetQuery | null;
  items: Asset[];
  total: number;
  nextOffset: number;
  counts: AssetListPage["counts"] | null;
  error: string | null;
  loadingMore: boolean;
  moreError: string | null;
}

const INITIAL: PagesState = {
  key: "",
  refreshing: false,
  query: null,
  items: [],
  total: 0,
  nextOffset: 0,
  counts: null,
  error: null,
  loadingMore: false,
  moreError: null,
};

function matchesQuery(asset: Asset, { type, q }: AssetQuery): boolean {
  return (!type || asset.type === type) && (!q || asset.name.toLowerCase().includes(q.toLowerCase()));
}

function bump(counts: PagesState["counts"], type: AssetType, delta: number): PagesState["counts"] {
  return counts ? { ...counts, [type]: Math.max(0, counts[type] + delta) } : counts;
}

export interface AssetPages {
  items: Asset[];
  total: number;
  counts: AssetListPage["counts"] | null;
  loading: boolean;
  refreshing: boolean;
  error: string | null;
  loadingMore: boolean;
  moreError: string | null;
  hasMore: boolean;
  loadMore: () => void;
  retry: () => void;
  add: (asset: Asset) => void;
  update: (asset: Asset) => void;
  remove: (asset: Asset) => void;
}

export function useAssetPages({ type, q }: { type?: AssetType; q: string }): AssetPages {
  const sessionVersion = useAuthStore.getState().sessionVersion;
  const key = `${sessionVersion}\0${JSON.stringify([type ?? null, q])}`;
  function initialPage(): PagesState {
    return { ...INITIAL, ...assetPagesCache.get(key), key, refreshing: true };
  }
  const [stored, setState] = useState(initialPage);
  const state = stored.key === key ? stored : initialPage();
  if (state !== stored) {
    const sameSession = stored.key.startsWith(`${sessionVersion}\0`);
    setState({ ...state, counts: state.counts ?? (sameSession ? stored.counts : null) });
  }
  const [reloadToken, setReloadToken] = useState(0);
  const controllerRef = useRef<AbortController | null>(null);
  const firstRef = useRef<AbortController | null>(null);
  const moreRef = useRef<AbortController | null>(null);
  // 只写入已提交的数据，翻页和本地编辑共用同一份快照。
  useLayoutEffect(() => {
    const { query, items, total, nextOffset, counts } = state;
    if (query && counts) assetPagesCache.set(state.key, { query, items, total, nextOffset, counts });
  }, [state]);

  const fetchPage = useCallback(
    (offset: number, signal: AbortSignal) =>
      API.listAssets({ type, q: q || undefined, limit: ASSET_PAGE_SIZE, offset }, { signal }),
    [type, q],
  );

  useEffect(() => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    firstRef.current = controller;
    moreRef.current = null;
    fetchPage(0, controller.signal).then(
      (page) => {
        if (controller.signal.aborted) return;
        firstRef.current = null;
        setState({ ...INITIAL, key, query: { type, q }, items: page.items, nextOffset: page.items.length, total: page.total, counts: page.counts });
      },
      (err: unknown) => {
        if (controller.signal.aborted) return;
        firstRef.current = null;
        setState((prev) => ({ ...INITIAL, key, counts: prev.counts, error: errMsg(err) }));
      },
    );
    return () => controller.abort();
  }, [fetchPage, key, type, q, reloadToken]);

  const hasMore = !state.refreshing && !state.error && state.nextOffset < state.total;

  const loadMore = useCallback(() => {
    if (!hasMore || state.loadingMore || state.moreError) return;
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    moreRef.current = controller;
    setState((prev) => ({ ...prev, loadingMore: true, moreError: null }));
    fetchPage(state.nextOffset, controller.signal).then(
      (page) => {
        if (controller.signal.aborted) return;
        moreRef.current = null;
        setState((prev) => {
          const seen = new Set(prev.items.map((item) => item.id));
          const fresh = page.items.filter((item) => !seen.has(item.id));
          return {
            ...prev,
            items: [...prev.items, ...fresh],
            nextOffset: page.items.length ? prev.nextOffset + page.items.length : page.total,
            total: page.total,
            counts: page.counts,
            loadingMore: false,
          };
        });
      },
      (err: unknown) => {
        if (controller.signal.aborted) return;
        moreRef.current = null;
        setState((prev) => ({ ...prev, loadingMore: false, moreError: errMsg(err) }));
      },
    );
  }, [fetchPage, hasMore, state.nextOffset, state.loadingMore, state.moreError]);

  const settleLocalChange = useCallback((next: (prev: PagesState) => PagesState) => {
    assetPagesCache.invalidateSiblings(sessionVersion, key);
    if (firstRef.current) {
      firstRef.current.abort();
      setReloadToken((n) => n + 1);
    }
    const pending = moreRef.current;
    moreRef.current = null;
    pending?.abort();
    setState((prev) => {
      const changed = next(prev);
      return pending ? { ...changed, loadingMore: false } : changed;
    });
  }, [sessionVersion, key]);

  const retry = useCallback(() => {
    if (state.moreError) {
      setState((prev) => ({ ...prev, moreError: null }));
      return;
    }
    setState((prev) => ({ ...prev, refreshing: true, error: null }));
    setReloadToken((n) => n + 1);
  }, [state.moreError]);

  const add = useCallback(
    (asset: Asset) =>
      settleLocalChange((prev) => {
        if (!prev.query || !matchesQuery(asset, { q: prev.query.q })) return prev;
        const counts = bump(prev.counts, asset.type, 1);
        if (!matchesQuery(asset, prev.query)) return { ...prev, counts };
        return { ...prev, counts, items: [asset, ...prev.items], nextOffset: prev.nextOffset + 1, total: prev.total + 1 };
      }),
    [settleLocalChange],
  );

  const update = useCallback(
    (asset: Asset) =>
      settleLocalChange((prev) => {
        if (!prev.query || !prev.items.some((item) => item.id === asset.id)) return prev;
        const items = prev.items.filter((item) => item.id !== asset.id);
        if (matchesQuery(asset, prev.query)) return { ...prev, items: [asset, ...items] };
        return {
          ...prev,
          items,
          nextOffset: Math.max(0, prev.nextOffset - 1),
          total: Math.max(0, prev.total - 1),
          counts: bump(prev.counts, asset.type, -1),
        };
      }),
    [settleLocalChange],
  );

  const remove = useCallback(
    (asset: Asset) =>
      settleLocalChange((prev) => {
        if (!prev.items.some((item) => item.id === asset.id)) return prev;
        return {
          ...prev,
          items: prev.items.filter((item) => item.id !== asset.id),
          nextOffset: Math.max(0, prev.nextOffset - 1),
          total: Math.max(0, prev.total - 1),
          counts: bump(prev.counts, asset.type, -1),
        };
      }),
    [settleLocalChange],
  );

  return {
    items: state.items,
    total: state.total,
    counts: state.counts,
    loading: !state.query && !state.error,
    refreshing: state.refreshing && !!state.query,
    error: state.error,
    loadingMore: state.loadingMore,
    moreError: state.moreError,
    hasMore,
    loadMore,
    retry,
    add,
    update,
    remove,
  };
}
