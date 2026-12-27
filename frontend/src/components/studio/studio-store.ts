import { useCallback, useLayoutEffect, useRef } from "react";
import { create } from "zustand";
import {
  safeLocalStorageGet,
  safeLocalStorageSet,
} from "@/utils/storage";
import { STUDIO_COLUMN_WIDTHS as W, type StudioSidebarPreference } from "./layout/plan-layout";
import { buildStudioPath, parseStudioLocation } from "./studio-location";

/**
 * 新工作台的壳层状态：本机布局偏好、推开式抽屉开合，以及「处理完返回原处」的返回栈。
 *
 * 返回点由地址（阶段、集、对象、会话）+ 视图状态（筛选、勾选等写在 viewState[key] 的值，key 全工作台唯一）
 * + 滚动位置（经 useStudioScrollMemory 登记的滚动容器）组成。定位时压栈，返回时整体恢复。
 * 切换项目或离开新工作台时清空；返回只恢复位置与视图状态，不回滚已完成的编辑。
 */

const SIDEBAR_KEY = "arcreel_studio_sidebar";
const SESSIONS_KEY = "arcreel_studio_sessions_collapsed";
const RETURN_STACK_LIMIT = 8;

export interface StudioReturnPoint {
  href: string;
  viewState: Record<string, unknown>;
  scroll: Record<string, { top: number; left: number }>;
}

export type MobileStudioOverlay = "none" | "sidebar" | "inspector" | "bin";

interface StudioShellState {
  project: string | null;
  sidebarPreference: StudioSidebarPreference;
  agentWidth: number | null;
  inspectorWidth: number | null;
  setColumnWidth: (column: "agent" | "inspector", width: number | null) => void;
  sessionsCollapsed: boolean;
  inspectorDrawerOpen: boolean;
  mobileOverlay: MobileStudioOverlay;
  setMobileOverlay: (overlay: MobileStudioOverlay) => void;
  viewState: Record<string, unknown>;
  returnStack: StudioReturnPoint[];
  /** 最近一次停留的工作台地址；项目设置的「返回工作台」回到这里。 */
  lastWorkbenchHref: string | null;
  /** 仅显式查看镜头时登记，卡片就绪或离开目标地址时清除。 */
  materialDraft?: { project: string; draft: import("@/types/materials").FreeGenerationEstimateRequest };
  pendingShotHref: string | null;
  setPendingShotHref: (href: string | null) => void;
  pendingScroll: StudioReturnPoint["scroll"];
  setSidebarPreference: (preference: StudioSidebarPreference) => void;
  setSessionsCollapsed: (collapsed: boolean) => void;
  setInspectorDrawerOpen: (open: boolean) => void;
  setViewState: (key: string, value: unknown) => void;
  setLastWorkbenchHref: (href: string) => void;
  enterProject: (project: string | null) => void;
  pushReturnPoint: (href: string) => void;
  popReturnPoint: () => StudioReturnPoint | null;
  clearReturnPoints: () => void;
  consumePendingScroll: (key: string) => { top: number; left: number } | null;
}

const LAST_WORKBENCH_KEY = "arcreel:studio:lastWorkbench:";

/** 只恢复本项目的创作对象。用路由模型重建链接，不信任存储里的跳转地址。 */
export function readLastWorkbench(project: string | null): string | null {
  if (!project) return null;
  const href = safeLocalStorageGet(LAST_WORKBENCH_KEY + project);
  if (!href) return null;
  const [path, search] = href.split("?");
  const target = parseStudioLocation(path, search ?? "");
  if (!target || target.project !== project || target.view === "settings" || target.legacyAssetEpisode ||
    (target.view === "workbench" && !target.episode)) return null;
  return buildStudioPath({ ...target, session: null, approvalId: null, review: undefined });
}

function readPreference(): StudioSidebarPreference {
  const value = safeLocalStorageGet(SIDEBAR_KEY);
  return value === "rail" || value === "full" ? value : "auto";
}

function columnWidth(column: "agent" | "inspector", value: number | null) {
  if (value === null || !Number.isFinite(value) || value <= 0) return null;
  return column === "agent" ? Math.max(W.agentMin, Math.min(value, W.agentMax))
    : Math.max(W.outlineMin, Math.min(value, W.inspectorMax));
}

function readSessionsCollapsed(): boolean {
  return safeLocalStorageGet(SESSIONS_KEY) === "1";
}

const LAST_EPISODES_KEY = "arcreel_studio_last_episodes";
const LAST_EPISODES_LIMIT = 50;

function readLastEpisodes(): [string, number][] {
  try {
    const value: unknown = JSON.parse(safeLocalStorageGet(LAST_EPISODES_KEY) ?? "[]");
    return Array.isArray(value)
      ? value.filter((item): item is [string, number] => Array.isArray(item) && typeof item[0] === "string" && Number.isInteger(item[1]))
      : [];
  } catch {
    return [];
  }
}

/** 本机记住每个项目最近停留的集；从大厅或胶囊进入项目根时优先回到这里。 */
export function rememberEpisode(project: string, episode: number) {
  const rest = readLastEpisodes().filter(([name]) => name !== project);
  safeLocalStorageSet(LAST_EPISODES_KEY, JSON.stringify([[project, episode], ...rest].slice(0, LAST_EPISODES_LIMIT)));
}

/** 最近停留的集仍在项目里才采用，否则落到播出顺序首集；分集已删或换了项目时不会跳错集。 */
export function entryEpisode(project: string, episodes: readonly { episode: number }[]): number | null {
  const remembered = readLastEpisodes().find(([name]) => name === project)?.[1];
  return episodes.find((entry) => entry.episode === remembered)?.episode ?? episodes[0]?.episode ?? null;
}

const scrollContainers = new Map<string, HTMLElement>();

function readScroll(): StudioReturnPoint["scroll"] {
  const scroll: StudioReturnPoint["scroll"] = {};
  for (const [key, element] of scrollContainers) scroll[key] = { top: element.scrollTop, left: element.scrollLeft };
  return scroll;
}

export const useStudioStore = create<StudioShellState>((set, get) => ({
  project: null,
  sidebarPreference: readPreference(),
  agentWidth: columnWidth("agent", Number(safeLocalStorageGet("arcreel_studio_agent_width"))),
  inspectorWidth: columnWidth("inspector", Number(safeLocalStorageGet("arcreel_studio_inspector_width"))),
  setColumnWidth: (column, value) => {
    const width = columnWidth(column, value);
    if (get()[`${column}Width`] === width) return;
    safeLocalStorageSet(`arcreel_studio_${column}_width`, width === null ? "" : String(width));
    set(column === "agent" ? { agentWidth: width } : { inspectorWidth: width });
  },
  sessionsCollapsed: readSessionsCollapsed(),
  inspectorDrawerOpen: false,
  mobileOverlay: "none",
  viewState: {},
  returnStack: [],
  lastWorkbenchHref: null,
  pendingShotHref: null,
  setPendingShotHref: (pendingShotHref) => set({ pendingShotHref }),
  pendingScroll: {},
  setSidebarPreference: (preference) => {
    safeLocalStorageSet(SIDEBAR_KEY, preference);
    set({ sidebarPreference: preference });
  },
  setSessionsCollapsed: (collapsed) => {
    safeLocalStorageSet(SESSIONS_KEY, collapsed ? "1" : "0");
    set({ sessionsCollapsed: collapsed });
  },
  setMobileOverlay: (mobileOverlay) => set({ mobileOverlay, inspectorDrawerOpen: mobileOverlay === "inspector" }),
  setInspectorDrawerOpen: (open) => {
    const { mobileOverlay, setMobileOverlay } = get();
    if (open) setMobileOverlay("inspector");
    else setMobileOverlay(mobileOverlay === "inspector" ? "none" : mobileOverlay);
  },
  setViewState: (key, value) => set((state) => ({ viewState: { ...state.viewState, [key]: value } })),
  setLastWorkbenchHref: (href) => {
    const project = get().project;
    if (project !== null) {
      safeLocalStorageSet(LAST_WORKBENCH_KEY + project, href);
    }
    set({ lastWorkbenchHref: href });
  },
  enterProject: (project) => {
    if (get().project === project) return;
    set({
      project,
      materialDraft: undefined,
      viewState: {},
      returnStack: [],
      lastWorkbenchHref: readLastWorkbench(project),
      pendingShotHref: null,
      pendingScroll: {},
      inspectorDrawerOpen: false,
      mobileOverlay: "none",
    });
  },
  pushReturnPoint: (href) =>
    set((state) => ({
      returnStack: [...state.returnStack, { href, viewState: { ...state.viewState }, scroll: readScroll() }].slice(
        -RETURN_STACK_LIMIT,
      ),
    })),
  popReturnPoint: () => {
    const stack = get().returnStack;
    const point = stack.at(-1) ?? null;
    if (!point) return null;
    set({ returnStack: stack.slice(0, -1), viewState: point.viewState, pendingScroll: point.scroll, pendingShotHref: null });
    return point;
  },
  clearReturnPoints: () => set({ returnStack: [] }),
  consumePendingScroll: (key) => {
    const pending = get().pendingScroll[key];
    if (!pending) return null;
    const { [key]: _consumed, ...rest } = get().pendingScroll;
    set({ pendingScroll: rest });
    return pending;
  },
}));

/** 登记一个滚动容器：定位时记下它的滚动位置，返回原处时恢复。列表数据就绪前传 null，避免在空容器消费滚动位置。 */
export function useStudioScrollMemory<T extends HTMLElement>(key: string | null) {
  const elementRef = useRef<T | null>(null);
  const pending = useStudioStore((state) => key === null ? undefined : state.pendingScroll[key]);
  useLayoutEffect(() => {
    const element = elementRef.current;
    if (key === null || !pending || !element) return;
    const restored = useStudioStore.getState().consumePendingScroll(key);
    if (restored) element.scrollTo({ top: restored.top, left: restored.left });
  }, [key, pending]);
  return useCallback(
    (element: T | null) => {
      if (key === null) return;
      const previous = elementRef.current;
      elementRef.current = element;
      if (element) scrollContainers.set(key, element);
      else if (previous && scrollContainers.get(key) === previous) scrollContainers.delete(key);
    },
    [key],
  );
}
