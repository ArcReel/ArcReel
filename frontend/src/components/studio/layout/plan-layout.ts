/**
 * 新工作台列宽预算：先计算再绘制，任何一栏都不被挤坏。
 *
 * 参考宽度按根字号 14px 给出，实际宽度按 rootFontSize / 14 缩放；断点（1280、1180）按视口 CSS 像素判断。
 * 空间不足时严格按以下顺序让位，每步后重新计算舞台余宽，够了就停：
 *   1. sidebar-rail      侧栏收成图标栏（用户固定展开时跳过，留到第 5 步）
 *   2. inspector-min     检查器收窄到 320
 *   3. agent-min         Agent 收窄到 340
 *   4. bin-narrow        剪辑素材库进入窄态
 *   5. sidebar-forced    用户固定展开的侧栏也收成图标栏
 *   6. inspector-drawer  视口 < 1280 且舞台仍低于硬下限时，检查器改为推开式抽屉
 * 视口 < 1180 时检查器与 Agent 都改为抽屉（覆盖在舞台上），只保证可用。
 *
 * 16:9 项目的分镜舞台以 560 为期望宽度驱动前几步让位，但抽屉只由硬下限 400 触发：
 * 不为了更大的画面把检查器收成抽屉。
 */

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
  stageMin: 400,
  stageWide: 560,
} as const;

/** 视口小于此宽度时，检查器在舞台仍不够宽时改为推开式抽屉。 */
export const STUDIO_INSPECTOR_DRAWER_BELOW = 1280;
/** 视口小于此宽度时，检查器与 Agent 都改为抽屉。 */
export const STUDIO_DRAWERS_BELOW = 1180;

const BASE_FONT_SIZE = 14;

export type StudioSidebarPreference = "auto" | "rail" | "expanded";

export type StudioYieldStep =
  | "sidebar-rail"
  | "inspector-min"
  | "agent-min"
  | "bin-narrow"
  | "sidebar-forced"
  | "inspector-drawer";

export interface StudioLayoutInput {
  viewportWidth: number;
  rootFontSize: number;
  /** 当前阶段是否有检查器列（资产阶段只在选中资产时才有）。 */
  inspector: boolean;
  /** 当前阶段是否有素材库（剪辑阶段）。 */
  bin: boolean;
  /** 是否以 560 期望宽度驱动让位（16:9 项目的分镜阶段）。 */
  wideStage: boolean;
  agentOpen: boolean;
  sidebarPreference: StudioSidebarPreference;
  /** 检查器处于抽屉形态时，抽屉是否打开。 */
  inspectorDrawerOpen: boolean;
  /** 用户拖宽后的偏好宽度（CSS 像素）；不低于收窄宽度。 */
  agentWidth?: number | null;
  inspectorWidth?: number | null;
}

export type StudioColumnState = "off" | "pref" | "min" | "drawer";

export interface StudioLayoutPlan {
  /** columns：各栏并排占列；drawers：视口 < 1180，检查器与 Agent 覆盖在舞台上。 */
  mode: "columns" | "drawers";
  sidebar: "full" | "rail";
  sidebarPx: number;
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
  bin: "off" | "full" | "narrow" | "hidden";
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
  const px = (value: number) => value * scale;
  const gap = px(W.gap);
  const agentPref = Math.max(input.agentWidth ?? px(W.agent), px(W.agentMin));
  const inspectorPref = Math.max(input.inspectorWidth ?? px(W.inspector), px(W.inspectorMin));
  const stageMin = px(W.stageMin);
  const pinned = input.sidebarPreference === "expanded";
  const drawers = input.viewportWidth < STUDIO_DRAWERS_BELOW;

  const draft: Draft = {
    sidebar: input.sidebarPreference === "rail" ? "rail" : "full",
    agent: !input.agentOpen ? "off" : drawers ? "drawer" : "pref",
    inspector: !input.inspector ? "off" : drawers ? "drawer" : "pref",
    bin: input.bin ? "full" : "off",
  };

  const width = {
    sidebar: () => px(draft.sidebar === "rail" ? W.sidebarRail : W.sidebar),
    agent: () => (draft.agent === "pref" ? agentPref : draft.agent === "min" ? px(W.agentMin) : 0),
    inspector: () =>
      draft.inspector === "pref"
        ? inspectorPref
        : draft.inspector === "min" || draft.inspector === "docked"
          ? px(W.inspectorMin)
          : 0,
    bin: () => (draft.bin === "full" ? px(W.bin) : draft.bin === "narrow" ? px(W.binNarrow) : 0),
  };
  const stage = () => {
    const columns = [width.sidebar(), width.agent(), width.inspector(), width.bin()].filter((w) => w > 0);
    return input.viewportWidth - 2 * gap - columns.reduce((sum, w) => sum + w + gap, 0);
  };

  const want = input.wideStage && !pinned ? Math.max(stageMin, px(W.stageWide)) : stageMin;
  const steps: Array<{ id: StudioYieldStep; applies: () => boolean; apply: () => void; floor: number }> = [
    { id: "sidebar-rail", applies: () => draft.sidebar === "full" && !pinned, apply: () => (draft.sidebar = "rail"), floor: want },
    { id: "inspector-min", applies: () => draft.inspector === "pref", apply: () => (draft.inspector = "min"), floor: want },
    { id: "agent-min", applies: () => draft.agent === "pref", apply: () => (draft.agent = "min"), floor: want },
    { id: "bin-narrow", applies: () => draft.bin === "full", apply: () => (draft.bin = "narrow"), floor: want },
    { id: "sidebar-forced", applies: () => draft.sidebar === "full" && pinned, apply: () => (draft.sidebar = "rail"), floor: want },
    {
      id: "inspector-drawer",
      applies: () =>
        input.viewportWidth < STUDIO_INSPECTOR_DRAWER_BELOW && (draft.inspector === "pref" || draft.inspector === "min"),
      apply: () => (draft.inspector = "drawer"),
      floor: stageMin,
    },
  ];
  const taken: StudioYieldStep[] = [];
  for (const step of steps) {
    if (stage() >= step.floor) continue;
    if (!step.applies()) continue;
    step.apply();
    taken.push(step.id);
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

  const round = Math.round;
  return {
    mode: drawers ? "drawers" : "columns",
    sidebar: draft.sidebar,
    sidebarPx: round(width.sidebar()),
    agent: draft.agent,
    agentPx: round(width.agent()),
    inspector: draft.inspector === "docked" ? "drawer" : draft.inspector,
    inspectorPx: round(width.inspector()),
    inspectorDocked,
    agentDrawerPx: round(px(W.agentMin)),
    inspectorDrawerPx: round(px(W.inspectorMin)),
    bin: draft.bin,
    binPx: round(width.bin()),
    stagePx: round(stage()),
    stageMin: round(stageMin),
    stageWant: round(want),
    gap: round(gap),
    steps: taken,
  };
}
