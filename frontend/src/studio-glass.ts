import { useLayoutEffect, useSyncExternalStore } from "react";

/**
 * Studio Glass 作用域与无障碍偏好（本机偏好，不经后端保存）。
 *
 * - 作用域：useStudioGlassScope() 挂载期间给 <html> 加 data-studio-glass，css/studio-glass.css 的全部规则只在其下生效；
 *   卸载时移除，旧工作台不受影响。深浅主题沿用 theme.ts 的 .dark。
 * - 偏好：减少透明度与减弱动态各有「跟随系统 / 始终减少」两档。生效值 = 偏好为 reduce 或系统媒体查询命中，
 *   作用域内写成 data-sg-transparency / data-sg-motion（reduce 或 full），CSS 与 useStudioGlassReduced() 读同一结果。
 */
export const STUDIO_GLASS_PREFERENCES = ["system", "reduce"] as const;
export type StudioGlassPreference = (typeof STUDIO_GLASS_PREFERENCES)[number];
export type StudioGlassAspect = "transparency" | "motion";

const ASPECTS: Record<StudioGlassAspect, { storageKey: string; query: string; attribute: string }> = {
  transparency: {
    storageKey: "arcreel_reduce_transparency",
    query: "(prefers-reduced-transparency: reduce)",
    attribute: "data-sg-transparency",
  },
  motion: {
    storageKey: "arcreel_reduce_motion",
    query: "(prefers-reduced-motion: reduce)",
    attribute: "data-sg-motion",
  },
};
const ASPECT_NAMES = Object.keys(ASPECTS) as StudioGlassAspect[];
const SCOPE_ATTRIBUTE = "data-studio-glass";

const listeners = new Set<() => void>();
let scopeCount = 0;
let detachSources: (() => void) | null = null;

export function isStudioGlassPreference(value: unknown): value is StudioGlassPreference {
  return STUDIO_GLASS_PREFERENCES.includes(value as StudioGlassPreference);
}

export function getStudioGlassPreference(aspect: StudioGlassAspect): StudioGlassPreference {
  const stored = window.localStorage.getItem(ASPECTS[aspect].storageKey);
  return isStudioGlassPreference(stored) ? stored : "system";
}

function systemPrefersReduced(aspect: StudioGlassAspect): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia(ASPECTS[aspect].query).matches;
}

export function isStudioGlassReduced(aspect: StudioGlassAspect): boolean {
  return getStudioGlassPreference(aspect) === "reduce" || systemPrefersReduced(aspect);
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

export function setStudioGlassPreference(aspect: StudioGlassAspect, preference: StudioGlassPreference) {
  window.localStorage.setItem(ASPECTS[aspect].storageKey, preference);
  notify();
}

/** 系统设置与其他标签页的改动：有订阅者或作用域在场时才监听。 */
function ensureSources() {
  if (detachSources) return;
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || ASPECT_NAMES.some((aspect) => ASPECTS[aspect].storageKey === event.key)) notify();
  };
  window.addEventListener("storage", onStorage);
  const queries = typeof window.matchMedia === "function"
    ? ASPECT_NAMES.map((aspect) => window.matchMedia(ASPECTS[aspect].query))
    : [];
  for (const query of queries) query.addEventListener("change", notify);
  detachSources = () => {
    window.removeEventListener("storage", onStorage);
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

export function useStudioGlassPreference(aspect: StudioGlassAspect): StudioGlassPreference {
  return useSyncExternalStore(subscribe, () => getStudioGlassPreference(aspect));
}

/** 生效值：JS 驱动的动效（如面板形变）据此决定是否直接切换。 */
export function useStudioGlassReduced(aspect: StudioGlassAspect): boolean {
  return useSyncExternalStore(subscribe, () => isStudioGlassReduced(aspect));
}

/**
 * 新工作台的路由根调用一次；路由切换时新旧根短暂重叠也只在最后一个卸载时移除。
 * 用 layout effect 在首帧绘制前挂上作用域，避免先以旧 token 与旧字号闪一帧。
 */
export function useStudioGlassScope() {
  useLayoutEffect(() => {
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
