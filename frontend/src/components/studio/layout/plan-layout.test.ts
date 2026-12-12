import { describe, expect, it } from "vitest";
import { planStudioLayout, type StudioLayoutInput } from "./plan-layout";

const ROOT_FONT: Record<number, number> = { 1100: 14, 1179: 14, 1180: 14, 1279: 14, 1280: 14, 1440: 14, 1920: 15, 2560: 16 };

function plan(viewportWidth: number, patch: Partial<StudioLayoutInput> = {}) {
  return planStudioLayout({
    viewportWidth,
    rootFontSize: ROOT_FONT[viewportWidth] ?? 14,
    inspector: true,
    bin: false,
    wideStage: false,
    agentOpen: true,
    sidebarPreference: "auto",
    inspectorDrawerOpen: false,
    ...patch,
  });
}

const EDIT = { bin: true } as const;
const WIDE_SHOTS = { wideStage: true } as const;

describe("planStudioLayout", () => {
  it("宽屏全部保持参考宽度，宽度随根字号缩放", () => {
    expect(plan(1920)).toMatchObject({ sidebarPx: 257, agentPx: 407, inspectorPx: 364, steps: [], mode: "columns" });
    expect(plan(2560)).toMatchObject({ sidebarPx: 274, agentPx: 434, inspectorPx: 389, stageMin: 457, steps: [] });
  });

  it("15px 字号下按实际列宽和间距让位，舞台达到下限才展开侧栏", () => {
    for (const width of [1745, 1746, 1747]) {
      const layout = plan(width, { ...EDIT, rootFontSize: 15 });
      const { sidebarPx, agentPx, inspectorPx, binPx, gap, stagePx, stageMin } = layout;
      expect(stagePx).toBe(width - sidebarPx - agentPx - inspectorPx - binPx - 6 * gap);
      expect(stagePx).toBeGreaterThanOrEqual(stageMin);
      expect(layout.sidebar).toBe(width < 1747 ? "rail" : "full");
    }
  });

  it("空间不足时严格按 侧栏 → 检查器 → Agent → 素材库 的顺序让位，且只让到够用为止", () => {
    // 1440 竖屏分镜：参考宽度下舞台 440，已够下限，不让位
    expect(plan(1440).steps).toEqual([]);
    // 1440 剪辑：素材库占列，舞台 212 → 收侧栏后 396 仍不够 → 压检查器到 416 为止
    expect(plan(1440, EDIT)).toMatchObject({ steps: ["sidebar-rail", "inspector-min"], agent: "pref", bin: "full", stagePx: 416 });
    // 1280 剪辑：四步依次生效，舞台 236 → 256 → 296 → 452
    expect(plan(1280, EDIT)).toMatchObject({
      steps: ["sidebar-rail", "inspector-min", "agent-min", "bin-narrow"],
      sidebar: "rail",
      inspector: "min",
      agent: "min",
      bin: "narrow",
      stagePx: 452,
    });
    // 1280 竖屏分镜：收侧栏后 464 已够，不再压检查器与 Agent
    expect(plan(1280)).toMatchObject({ steps: ["sidebar-rail"], inspector: "pref", agent: "pref", stagePx: 464 });
    // 1180 竖屏分镜：继续压检查器、Agent，舞台 424，检查器仍占列
    expect(plan(1180)).toMatchObject({ steps: ["sidebar-rail", "inspector-min", "agent-min"], inspector: "min", stagePx: 424 });
  });

  it("16:9 分镜以 560 驱动让位，但不为期望宽度把检查器收成抽屉", () => {
    expect(plan(1440, WIDE_SHOTS)).toMatchObject({ steps: ["sidebar-rail"], stagePx: 624, stageWant: 560 });
    const narrow = plan(1180, WIDE_SHOTS);
    expect(narrow.stagePx).toBeLessThan(560);
    expect(narrow.stagePx).toBeGreaterThanOrEqual(400);
    expect(narrow.inspector).toBe("min");
  });

  it("手动收起不记作让位，只有恢复自动布局能展开时才允许展开", () => {
    const manual = { sidebarPreference: "rail" } as const;
    expect(plan(1440, manual)).toMatchObject({ sidebar: "rail", steps: [], canExpandSidebar: true });
    expect(plan(1440, { ...manual, ...WIDE_SHOTS })).toMatchObject({ stageWant: 560, canExpandSidebar: false });
    expect(plan(1440, { ...manual, ...EDIT })).toMatchObject({ steps: ["inspector-min"], canExpandSidebar: false });
    expect(plan(1440, WIDE_SHOTS)).toMatchObject({ sidebar: "rail", canExpandSidebar: false });
  });

  it("1280 断点：只有视口小于 1280 且舞台仍低于下限时，检查器才改为推开式抽屉", () => {
    // 1200 剪辑：四步让位后舞台 372 仍低于下限 → 检查器收成抽屉，舞台回到 700
    const at1200 = plan(1200, EDIT);
    expect(at1200.steps).toEqual(["sidebar-rail", "inspector-min", "agent-min", "bin-narrow", "inspector-drawer"]);
    expect(at1200).toMatchObject({ inspector: "drawer", inspectorPx: 0, mode: "columns", stagePx: 700 });
    // 1279 剪辑：四步让位后舞台 451 已够，检查器保持占列
    expect(plan(1279, EDIT)).toMatchObject({ inspector: "min", stagePx: 451 });
    // 同样不足的布局（放大根字号），1279 收抽屉，1280 起不再收抽屉
    expect(plan(1279, { ...EDIT, rootFontSize: 16 }).inspector).toBe("drawer");
    expect(plan(1280, { ...EDIT, rootFontSize: 16 }).inspector).toBe("min");
  });

  it("推开式抽屉打开后按收窄宽度占列，侧栏、Agent、素材库同时让位，舞台不低于下限", () => {
    const opened = plan(1180, { ...EDIT, inspectorDrawerOpen: true });
    expect(opened).toMatchObject({
      inspector: "drawer",
      inspectorDocked: true,
      inspectorPx: 320,
      sidebar: "rail",
      agent: "min",
      bin: "hidden",
      binPx: 0,
    });
    expect(opened.stagePx).toBeGreaterThanOrEqual(400);
  });

  it("1180 断点：小于 1180 时检查器与 Agent 都改为抽屉，不再占列", () => {
    const at1180 = plan(1180, EDIT);
    expect(at1180.mode).toBe("columns");
    expect(at1180.agentPx).toBeGreaterThan(0);
    const at1179 = plan(1179, EDIT);
    expect(at1179).toMatchObject({ mode: "drawers", agent: "drawer", agentPx: 0, inspector: "drawer", inspectorPx: 0 });
    expect(at1179.stagePx).toBeGreaterThanOrEqual(400);
    // 抽屉打开时覆盖舞台，不推开
    expect(plan(1179, { inspectorDrawerOpen: true })).toMatchObject({ inspectorDocked: false, inspectorPx: 0 });
  });

  it("矩阵内每个视口、阶段与开合组合都保证舞台不低于下限", () => {
    const crushed: string[] = [];
    for (const viewportWidth of [1180, 1280, 1440, 1920, 2560]) {
      for (const stage of [{}, EDIT, WIDE_SHOTS, { inspector: false }]) {
        for (const agentOpen of [true, false]) {
          for (const inspectorDrawerOpen of [true, false]) {
            const result = plan(viewportWidth, { ...stage, agentOpen, inspectorDrawerOpen });
            if (result.stagePx < result.stageMin) {
              crushed.push(JSON.stringify({ viewportWidth, stage, agentOpen, inspectorDrawerOpen, stagePx: result.stagePx }));
            }
          }
        }
      }
    }
    expect(crushed).toEqual([]);
  });
});
