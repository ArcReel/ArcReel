import { MOBILE_BREAKPOINT_PX } from "@/hooks/useIsMobile";
import type { StudioStage } from "../studio-location";

const STAGE_MIN = { script: 440, source: 440, assets: 420, materials: 420, shots: 400, edit: 352, settings: 660 } as const;

export const STUDIO_COLUMN_WIDTHS = {
  gap: 8,
  sidebar: 240,
  sidebarRail: 56,
  agent: 380,
  agentMin: 340,
  inspector: 340,
  inspectorMin: 320,
  bin: 220,
  binNarrow: 64,
  outline: 290,
  outlineMin: 260,
  agentMax: 520,
  inspectorMax: 480,
  stageWide: 560,
} as const;

/** 视口小于此宽度时，检查器在舞台仍不够宽时改为推开式抽屉。 */
export const STUDIO_INSPECTOR_DRAWER_BELOW = 1280;
/** 视口小于此宽度时，检查器与 Agent 都改为抽屉。 */
export const STUDIO_DRAWERS_BELOW = 1180;

export const STUDIO_MOBILE_BELOW = MOBILE_BREAKPOINT_PX;

const BASE_FONT_SIZE = 14;

export type StudioSidebarPreference = "auto" | "full" | "rail";

export type StudioYieldStep =
  | "side"
  | "side-forced"
  | "inspector-min"
  | "agent-min"
  | "bin-narrow"
  | "inspector-drawer";

export interface StudioLayoutInput {
  desktopChrome?: "darwin" | "win32" | null;
  viewportWidth: number;
  rootFontSize: number;
  stage: StudioStage | "settings" | "source" | "assets" | "materials";
  inspectorKind: "none" | "outline" | "detail";
  /** 是否以 560 期望宽度驱动让位（16:9 项目的分镜阶段）。 */
  wideStage: boolean;
  agentOpen: boolean;
  sidebarPreference: StudioSidebarPreference;
  /** 检查器处于抽屉形态时，抽屉是否打开。 */
  inspectorDrawerOpen: boolean;
  /** 用户偏好按 14px 根字号记录，跨屏时与默认列宽一起缩放。 */
  agentWidth?: number | null;
  inspectorWidth?: number | null;
}

export type StudioColumnState = "off" | "pref" | "min" | "drawer";

export interface StudioLayoutPlan {
  /** columns 并排占列，drawers 覆盖舞台，mobile 仅舞台占列。 */
  mode: "columns" | "drawers" | "mobile";
  sidebar: "full" | "rail" | "sheet";
  sidebarPx: number;
  leftGutter: number;
  scale: number;
  inspectorMin: number;
  canExpandSidebar: boolean;
  agent: StudioColumnState;
  /** 占列宽度；抽屉形态为 0。 */
  agentPx: number;
  inspector: StudioColumnState;
  inspectorPx: number;
  /** 推开式抽屉已打开：检查器按收窄宽度占列，侧栏、Agent、素材库同时让位。 */
  inspectorDocked: boolean;
  /** 抽屉面板宽度（Agent 与检查器抽屉形态使用）。 */
  agentDrawerPx: number;
  inspectorDrawerPx: number;
  bin: "off" | "full" | "narrow" | "hidden" | "sheet";
  binPx: number;
  stagePx: number;
  stageMin: number;
  stageWant: number;
  gap: number;
  steps: StudioYieldStep[];
}

interface Draft {
  sidebar: "full" | "rail";
  agent: StudioColumnState;
  inspector: StudioColumnState | "docked";
  bin: "off" | "full" | "narrow" | "hidden";
}

export function planStudioLayout(input: StudioLayoutInput): StudioLayoutPlan {
  const W = STUDIO_COLUMN_WIDTHS;
  const scale = input.rootFontSize / BASE_FONT_SIZE;
  // 预算按实际渲染的整数列宽和间距计算，避免分别取整后挤占舞台。
  const px = (value: number) => Math.round(value * scale);
  const gap = input.desktopChrome ? W.gap : px(W.gap);
  const outline = input.inspectorKind === "outline";
  const inspectorMin = outline ? W.outlineMin : W.inspectorMin;
  const defaultInspector = outline ? W.outline : W.inspector;
  const agentPref = px(Math.min(W.agentMax, Math.max(input.agentWidth ?? W.agent, W.agentMin)));
  const inspectorPref = px(Math.min(W.inspectorMax, Math.max(input.inspectorWidth ?? defaultInspector, inspectorMin)));
  const stageMin = px(STAGE_MIN[input.stage]);
  const drawers = input.viewportWidth < STUDIO_DRAWERS_BELOW;
  const pinned = input.sidebarPreference === "full";
  const readingWithAgent = input.stage === "source" && input.agentOpen && !drawers;
  const wide = readingWithAgent || (input.stage === "shots" && input.wideStage && !pinned);
  const want = wide ? px(W.stageWide) : input.stage === "edit" ? px(400) : stageMin;
  const base: Draft = {
    sidebar: input.sidebarPreference === "rail" ? "rail" : "full",
    agent: !input.agentOpen ? "off" : drawers ? "drawer" : "pref",
    inspector: input.inspectorKind === "none" ? "off" : drawers ? "drawer" : "pref",
    bin: input.stage === "edit" && input.inspectorKind !== "none" ? "full" : "off",
  };
  if (input.viewportWidth < STUDIO_MOBILE_BELOW) {
    return {
      mode: "mobile", scale, inspectorMin, stageMin, stageWant: want,
      sidebar: "sheet", sidebarPx: 0, canExpandSidebar: false,
      agent: base.agent, agentPx: 0, agentDrawerPx: input.viewportWidth,
      inspector: input.inspectorKind === "none" ? "off" : "drawer",
      inspectorPx: 0, inspectorDocked: false, inspectorDrawerPx: input.viewportWidth,
      bin: base.bin === "full" ? "sheet" : "off", binPx: 0,
      leftGutter: 0, gap: 0, stagePx: input.viewportWidth, steps: [],
    };
  }
  let draft = { ...base };

  const rail = input.desktopChrome ? 64 : px(W.sidebarRail);
  const full = px(input.desktopChrome ? 224 : W.sidebar);
  const width = {
    sidebar: () => draft.sidebar === "rail" ? rail : full,
    agent: () => (draft.agent === "pref" ? agentPref : draft.agent === "min" ? px(W.agentMin) : 0),
    inspector: () =>
      draft.inspector === "pref"
        ? inspectorPref
        : draft.inspector === "min" || draft.inspector === "docked"
          ? px(inspectorMin)
          : 0,
    bin: () => (draft.bin === "full" ? px(W.bin) : draft.bin === "narrow" ? px(W.binNarrow) : 0),
  };
  const stage = () => {
    const columns = [width.sidebar(), width.agent(), width.inspector(), width.bin()].filter((w) => w > 0);
    return input.viewportWidth - 2 * gap - columns.reduce((sum, w) => sum + w + gap, 0);
  };

  const yields: Record<StudioYieldStep, Partial<Draft>> = {
    side: { sidebar: "rail" },
    "inspector-min": { inspector: "min" },
    "agent-min": { agent: "min" },
    "bin-narrow": { bin: "narrow" },
    "side-forced": { sidebar: "rail" },
    "inspector-drawer": { inspector: "drawer" },
  };
  let taken: StudioYieldStep[] = [];
  function take(id: StudioYieldStep, enabled: boolean) {
    if (!enabled || stage() >= want) return;
    Object.assign(draft, yields[id]);
    taken.push(id);
  }
  // 原文与 Agent 并排时，先收起检查器，保留正文宽度。展开仍走原生推开式抽屉。
  take("inspector-drawer", readingWithAgent && base.inspector === "pref");
  take("inspector-min", draft.inspector === "pref" && inspectorPref > px(inspectorMin));
  take("agent-min", base.agent === "pref" && agentPref > px(W.agentMin));
  take("bin-narrow", base.bin === "full");
  // 期望宽度只驱动列宽收紧，舞台低于下限才收起侧栏。
  take("side", input.sidebarPreference === "auto" && stage() < stageMin);
  take("side-forced", pinned && stage() < stageMin);
  take("inspector-drawer", !readingWithAgent && input.stage !== "assets" && base.inspector === "pref" &&
    input.viewportWidth < STUDIO_INSPECTOR_DRAWER_BELOW && stage() < stageMin);

  // 后一次让位可能已释放足够空间。按原顺序从头重放，避免恢复检查器宽度时覆盖抽屉状态。
  for (let i = taken.length - 2; i >= 0; i--) {
    const keep = draft;
    const trial = taken.filter((_, j) => i !== j);
    draft = { ...base };
    for (const id of trial) Object.assign(draft, yields[id]);
    if (stage() >= want) taken = trial;
    else draft = keep;
  }

  // 推开式抽屉打开：检查器按收窄宽度占列，把其他栏推到各自的收窄形态。
  let inspectorDocked = false;
  if (!drawers && draft.inspector === "drawer" && input.inspectorDrawerOpen) {
    inspectorDocked = true;
    draft.inspector = "docked";
    draft.sidebar = "rail";
    if (draft.agent === "pref") draft.agent = "min";
    if (draft.bin !== "off") draft.bin = "hidden";
  }

  return {
    mode: drawers ? "drawers" : "columns",
    sidebar: draft.sidebar,
    sidebarPx: width.sidebar(),
    leftGutter: gap,
    scale,
    inspectorMin,
    canExpandSidebar: draft.sidebar === "full" || (!pinned && !inspectorDocked &&
      planStudioLayout({ ...input, sidebarPreference: "full" }).sidebar === "full"),
    agent: draft.agent,
    agentPx: width.agent(),
    inspector: draft.inspector === "docked" ? "drawer" : draft.inspector,
    inspectorPx: width.inspector(),
    inspectorDocked,
    agentDrawerPx: px(W.agentMin),
    inspectorDrawerPx: px(inspectorMin),
    bin: draft.bin,
    binPx: width.bin(),
    stagePx: stage(),
    stageMin,
    stageWant: want,
    gap,
    steps: taken,
  };
}
