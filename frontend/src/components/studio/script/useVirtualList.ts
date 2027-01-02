import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

export type VirtualSegment =
  | { type: "spacer"; key: string; height: number }
  | { type: "item"; index: number; key: string };

interface UseVirtualListOptions {
  count: number;
  getKey: (index: number) => string;
  estimateHeight: number;
  overscanPx?: number;
  threshold?: number;
  fallbackViewportHeight?: number;
  includeMargin?: boolean;
  scrollElement?: HTMLElement | null;
  listElement?: HTMLElement | null;
  pinnedIndices?: readonly number[];
  visible?: boolean;
}

function findScrollParent(el: HTMLElement | null): HTMLElement | null {
  let node = el?.parentElement ?? null;
  while (node) {
    const { overflowY } = window.getComputedStyle(node);
    if (overflowY === "auto" || overflowY === "scroll" || overflowY === "overlay") {
      return node;
    }
    node = node.parentElement;
  }
  return null;
}

function computeListOffsetTop(scrollEl: HTMLElement, listEl: HTMLElement | null): number {
  if (!listEl) return 0;
  const scrollRect = scrollEl.getBoundingClientRect();
  const listRect = listEl.getBoundingClientRect();
  // In non-layout environments (e.g., jsdom) rects are zeroed and do not reflect scrollTop.
  if (scrollRect.height === 0 && listRect.height === 0) return 0;
  const paddingTop = parseFloat(window.getComputedStyle(listEl).paddingTop) || 0;
  return Math.max(0, listRect.top - scrollRect.top + scrollEl.scrollTop + paddingTop);
}

export function useVirtualList({
  count,
  getKey,
  estimateHeight,
  overscanPx = 600,
  threshold = 24,
  fallbackViewportHeight = 900,
  includeMargin = false,
  scrollElement = null,
  listElement = null,
  pinnedIndices,
  visible = true,
}: UseVirtualListOptions) {
  const virtualized = count > threshold;
  const [heights, setHeights] = useState<ReadonlyMap<string, number>>(() => new Map());
  const pendingHeightsRef = useRef(new Map<string, number>());
  const measuredHeightsRef = useRef(new Map<string, number>());
  const elementToKeyRef = useRef(new Map<HTMLElement, string>());
  const keyToElementRef = useRef(new Map<string, HTMLElement>());
  const refCallbacksRef = useRef(new Map<string, (el: HTMLElement | null) => void>());
  const observerRef = useRef<ResizeObserver | null>(null);
  const scrollElRef = useRef<HTMLElement | null>(null);
  const listOffsetTopRef = useRef(0);
  const lastOffsetsRef = useRef<Float64Array>(new Float64Array(0));
  const keyToIndexRef = useRef(new Map<string, number>());
  const measureRafRef = useRef(0);
  const [viewport, setViewport] = useState({ scrollTop: 0, height: 0, listOffsetTop: 0 });

  const scheduleMeasureFlush = useCallback(() => {
    if (measureRafRef.current) return;
    measureRafRef.current = window.requestAnimationFrame(() => {
      measureRafRef.current = 0;
      const pending = pendingHeightsRef.current;
      if (pending.size === 0) return;
      const updates = Array.from(pending.entries());
      pending.clear();
      setHeights((prev) => {
        const next = new Map(prev);
        for (const [k, v] of updates) next.set(k, v);
        return next;
      });
    });
  }, []);

  const recordHeight = useCallback(
    (el: HTMLElement, key: string) => {
      const height = el.getBoundingClientRect().height;
      if (height <= 0) return;
      const marginBottom = includeMargin ? parseFloat(window.getComputedStyle(el).marginBottom) || 0 : 0;
      const total = height + marginBottom;
      const prev = measuredHeightsRef.current.get(key);
      if (prev !== undefined && Math.abs(prev - total) < 1) return;
      const oldHeight = prev ?? estimateHeight;
      measuredHeightsRef.current.set(key, total);
      pendingHeightsRef.current.set(key, total);

      // Keep visible items stationary when an offscreen item above the viewport changes measured height.
      // Never shift scrollTop while the user is actively focused inside this item.
      const scrollEl = scrollElRef.current;
      const activeEl = document.activeElement;
      if (scrollEl && scrollEl.scrollTop > 0 && (!activeEl || !el.contains(activeEl))) {
        const idx = keyToIndexRef.current.get(key);
        const offsets = lastOffsetsRef.current;
        if (idx !== undefined && idx < offsets.length - 1) {
          const itemTop = offsets[idx];
          const relTop = Math.max(0, scrollEl.scrollTop - listOffsetTopRef.current);
          if (itemTop + oldHeight <= relTop) {
            scrollEl.scrollTop = Math.max(0, scrollEl.scrollTop + (total - oldHeight));
          }
        }
      }
      scheduleMeasureFlush();
    },
    [estimateHeight, includeMargin, scheduleMeasureFlush],
  );

  const recordHeightRef = useRef(recordHeight);
  useLayoutEffect(() => {
    recordHeightRef.current = recordHeight;
  }, [recordHeight]);

  useEffect(() => {
    const pendingHeights = pendingHeightsRef.current;
    if (!virtualized || typeof ResizeObserver === "undefined") {
      pendingHeights.clear();
      return;
    }
    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const el = entry.target as HTMLElement;
        const key = elementToKeyRef.current.get(el);
        if (key !== undefined) recordHeightRef.current(el, key);
      }
    });
    observerRef.current = observer;
    for (const [el, key] of elementToKeyRef.current) {
      observer.observe(el);
      recordHeightRef.current(el, key);
    }
    return () => {
      observer.disconnect();
      observerRef.current = null;
      pendingHeights.clear();
      if (measureRafRef.current) {
        window.cancelAnimationFrame(measureRafRef.current);
        measureRafRef.current = 0;
      }
    };
  }, [virtualized]);

  useLayoutEffect(() => {
    if (!virtualized) {
      scrollElRef.current = null;
      listOffsetTopRef.current = 0;
      return;
    }
    const target = scrollElement ?? findScrollParent(listElement);
    scrollElRef.current = target;
    if (!target) return;

    let raf = 0;
    const sync = (measureOffset: boolean) => {
      raf = 0;
      const nextTop = target.scrollTop;
      const nextHeight = target.clientHeight;
      const nextOffset = measureOffset ? computeListOffsetTop(target, listElement) : listOffsetTopRef.current;
      listOffsetTopRef.current = nextOffset;
      setViewport((prev) =>
        Math.abs(prev.scrollTop - nextTop) < 1 &&
        Math.abs(prev.height - nextHeight) < 1 &&
        Math.abs(prev.listOffsetTop - nextOffset) < 1
          ? prev
          : { scrollTop: nextTop, height: nextHeight, listOffsetTop: nextOffset },
      );
    };
    const onScroll = () => {
      if (!raf) raf = window.requestAnimationFrame(() => sync(false));
    };
    const onResize = () => {
      if (!raf) raf = window.requestAnimationFrame(() => sync(true));
    };

    sync(true);
    target.addEventListener("scroll", onScroll, { passive: true });
    let resizeObserver: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      resizeObserver = new ResizeObserver(onResize);
      resizeObserver.observe(target);
    } else {
      window.addEventListener("resize", onResize);
    }
    return () => {
      target.removeEventListener("scroll", onScroll);
      if (resizeObserver) resizeObserver.disconnect();
      else window.removeEventListener("resize", onResize);
      if (raf) window.cancelAnimationFrame(raf);
    };
  }, [virtualized, scrollElement, listElement, visible]);

  const getItemRef = useCallback((key: string) => {
    let cb = refCallbacksRef.current.get(key);
    if (!cb) {
      cb = (el: HTMLElement | null) => {
        const prev = keyToElementRef.current.get(key);
        if (prev && prev !== el) {
          observerRef.current?.unobserve(prev);
          elementToKeyRef.current.delete(prev);
          keyToElementRef.current.delete(key);
        }
        if (el) {
          keyToElementRef.current.set(key, el);
          elementToKeyRef.current.set(el, key);
          observerRef.current?.observe(el);
          recordHeightRef.current(el, key);
        }
      };
      refCallbacksRef.current.set(key, cb);
    }
    return cb;
  }, []);

  const layout = useMemo(() => {
    if (!virtualized || count === 0) return null;
    const keys = new Array<string>(count);
    const offsets = new Float64Array(count + 1);
    const keyToIndex = new Map<string, number>();
    for (let i = 0; i < count; i++) {
      const key = getKey(i);
      keys[i] = key;
      keyToIndex.set(key, i);
      offsets[i + 1] = offsets[i] + (heights.get(key) ?? estimateHeight);
    }
    return { keys, offsets, keyToIndex };
  }, [virtualized, count, getKey, heights, estimateHeight]);

  useLayoutEffect(() => {
    if (layout) {
      lastOffsetsRef.current = layout.offsets;
      keyToIndexRef.current = layout.keyToIndex;
      // Prune stale cached callbacks/heights when the underlying list keys churn (e.g., source cuts).
      const maxEntries = Math.max(64, count * 2);
      if (refCallbacksRef.current.size > maxEntries) {
        for (const key of refCallbacksRef.current.keys()) {
          if (!layout.keyToIndex.has(key) && !keyToElementRef.current.has(key)) {
            refCallbacksRef.current.delete(key);
          }
        }
      }
      if (measuredHeightsRef.current.size > maxEntries) {
        for (const key of measuredHeightsRef.current.keys()) {
          if (!layout.keyToIndex.has(key)) measuredHeightsRef.current.delete(key);
        }
      }
    } else if (count === 0) {
      lastOffsetsRef.current = new Float64Array(0);
      keyToIndexRef.current = new Map();
      refCallbacksRef.current.clear();
      measuredHeightsRef.current.clear();
    }
  }, [layout, count]);

  if (count === 0) {
    return { segments: [] as VirtualSegment[], getItemRef, virtualized: false };
  }

  if (!virtualized || !layout) {
    const segments = new Array<VirtualSegment>(count);
    for (let i = 0; i < count; i++) {
      segments[i] = { type: "item", index: i, key: getKey(i) };
    }
    return { segments, getItemRef, virtualized: false };
  }

  const { keys, offsets } = layout;
  const effectiveHeight = viewport.height > 0 ? viewport.height : fallbackViewportHeight;
  const relTop = Math.max(0, viewport.scrollTop - viewport.listOffsetTop);
  const minY = Math.max(0, relTop - overscanPx);
  const maxY = relTop + effectiveHeight + overscanPx;

  let lo = 0;
  let hi = count - 1;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (offsets[mid + 1] <= minY) lo = mid + 1;
    else hi = mid;
  }
  const startIndex = lo;

  lo = startIndex;
  hi = count - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >>> 1;
    if (offsets[mid] < maxY) lo = mid;
    else hi = mid - 1;
  }
  const endIndex = lo;

  const renderedIndices: number[] = [];
  if (pinnedIndices && pinnedIndices.length > 0) {
    const set = new Set<number>();
    for (let i = startIndex; i <= endIndex; i++) set.add(i);
    for (const idx of pinnedIndices) {
      if (idx >= 0 && idx < count) set.add(idx);
    }
    for (const idx of set) renderedIndices.push(idx);
    renderedIndices.sort((a, b) => a - b);
  } else {
    for (let i = startIndex; i <= endIndex; i++) renderedIndices.push(i);
  }

  const segments: VirtualSegment[] = [];
  let cursor = 0;
  let spacerSlot = 0;
  for (const idx of renderedIndices) {
    if (idx > cursor) {
      const height = offsets[idx] - offsets[cursor];
      if (height > 0) {
        segments.push({ type: "spacer", key: `__vspacer_${spacerSlot++}`, height });
      }
    }
    segments.push({ type: "item", index: idx, key: keys[idx] });
    cursor = idx + 1;
  }
  if (cursor < count) {
    const height = offsets[count] - offsets[cursor];
    if (height > 0) {
      segments.push({ type: "spacer", key: "__vspacer_tail", height });
    }
  }

  return { segments, getItemRef, virtualized: true };
}
