import { useInsertionEffect, useSyncExternalStore } from "react";

type StudioGlassAspect = "transparency" | "motion";

const ASPECTS: Record<StudioGlassAspect, { query: string; attribute: string }> = {
  transparency: {
    query: "(prefers-reduced-transparency: reduce)",
    attribute: "data-sg-transparency",
  },
  motion: {
    query: "(prefers-reduced-motion: reduce)",
    attribute: "data-sg-motion",
  },
};
const ASPECT_NAMES = Object.keys(ASPECTS) as StudioGlassAspect[];
const SCOPE_ATTRIBUTE = "data-studio-glass";

const listeners = new Set<() => void>();
let scopeCount = 0;
let detachSources: (() => void) | null = null;

export function isStudioGlassReduced(aspect: StudioGlassAspect): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia(ASPECTS[aspect].query).matches;
}

function applyAttributes() {
  if (scopeCount === 0) return;
  const root = document.documentElement;
  for (const aspect of ASPECT_NAMES) {
    root.setAttribute(ASPECTS[aspect].attribute, isStudioGlassReduced(aspect) ? "reduce" : "full");
  }
}

function notify() {
  applyAttributes();
  for (const listener of listeners) listener();
}

function ensureSources() {
  if (detachSources) return;
  const queries = typeof window.matchMedia === "function"
    ? ASPECT_NAMES.map((aspect) => window.matchMedia(ASPECTS[aspect].query))
    : [];
  for (const query of queries) query.addEventListener("change", notify);
  detachSources = () => {
    for (const query of queries) query.removeEventListener("change", notify);
    detachSources = null;
  };
}

function releaseSources() {
  if (listeners.size === 0 && scopeCount === 0) detachSources?.();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  ensureSources();
  return () => {
    listeners.delete(listener);
    releaseSources();
  };
}

/** 生效值：JS 驱动的动效（如面板形变）据此决定是否直接切换。 */
export function useStudioGlassReduced(aspect: StudioGlassAspect): boolean {
  return useSyncExternalStore(subscribe, () => isStudioGlassReduced(aspect));
}

/**
 * 在子组件测量布局前应用主题，确保首屏骨架按 Studio 根字号计算列宽。
 */
export function useStudioGlassScope() {
  useInsertionEffect(() => {
    scopeCount += 1;
    ensureSources();
    document.documentElement.setAttribute(SCOPE_ATTRIBUTE, "");
    applyAttributes();
    return () => {
      scopeCount -= 1;
      if (scopeCount === 0) {
        const root = document.documentElement;
        root.removeAttribute(SCOPE_ATTRIBUTE);
        for (const aspect of ASPECT_NAMES) root.removeAttribute(ASPECTS[aspect].attribute);
      }
      releaseSources();
    };
  }, []);
}
