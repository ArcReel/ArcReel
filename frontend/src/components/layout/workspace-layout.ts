import { useSyncExternalStore } from "react";
import { WORKSPACE_ROUTE_EPISODES } from "@/app-routes";
import { safeLocalStorageGet, safeLocalStorageSet } from "@/utils/storage";

export const SIDEBAR_RAIL_WIDTH = 56;
export const SIDEBAR_MIN_WIDTH = 200;
export const SIDEBAR_MAX_WIDTH = 320;
export const SIDEBAR_DEFAULT_WIDTH = 256;
export const CANVAS_MIN_WIDTH = 480;
export const RESIZE_KEYBOARD_STEP = 16;

const SIDEBAR_WIDTH_STORAGE_KEY = "arcreel_workspace_sidebar_width";
const SIDEBAR_COLLAPSED_STORAGE_KEY = "arcreel_workspace_sidebar_collapsed";

export function clampSidebarWidth(value: number): number {
  if (!Number.isFinite(value)) return SIDEBAR_DEFAULT_WIDTH;
  return Math.min(SIDEBAR_MAX_WIDTH, Math.max(SIDEBAR_MIN_WIDTH, Math.round(value)));
}

export function readSidebarWidth(): number {
  const raw = safeLocalStorageGet(SIDEBAR_WIDTH_STORAGE_KEY);
  return raw ? clampSidebarWidth(parseInt(raw, 10)) : SIDEBAR_DEFAULT_WIDTH;
}

export function persistSidebarWidth(width: number): void {
  safeLocalStorageSet(SIDEBAR_WIDTH_STORAGE_KEY, String(clampSidebarWidth(width)));
}

export function readSidebarCollapsed(): boolean {
  return safeLocalStorageGet(SIDEBAR_COLLAPSED_STORAGE_KEY) === "true";
}

export function persistSidebarCollapsed(collapsed: boolean): void {
  safeLocalStorageSet(SIDEBAR_COLLAPSED_STORAGE_KEY, String(collapsed));
}

export function sidebarAutoCollapseReason(location: string, compact: boolean): "compact" | "episodes" | null {
  if (compact) return "compact";
  const path = location.replace(/(.)\/$/, "$1");
  if (path.startsWith(`/${WORKSPACE_ROUTE_EPISODES}/`)) return "episodes";
  return null;
}

const STANDARD_TIER_QUERY = "(min-width: 80rem)";

function subscribeTier(onChange: () => void): () => void {
  if (typeof window.matchMedia !== "function") return () => {};
  const query = window.matchMedia(STANDARD_TIER_QUERY);
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
}

function isCompactTier(): boolean {
  return typeof window.matchMedia === "function" && !window.matchMedia(STANDARD_TIER_QUERY).matches;
}

export function useCompactTier(): boolean {
  return useSyncExternalStore(subscribeTier, isCompactTier);
}

export const AGENT_PANEL_ID = "workspace-agent-panel";
export const AGENT_PANEL_TOGGLE_ID = "workspace-agent-toggle";
