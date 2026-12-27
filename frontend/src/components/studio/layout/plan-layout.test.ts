import { describe, expect, it } from "vitest";
import { planStudioLayout, type StudioLayoutInput } from "./plan-layout";

const ROOT_FONT: Record<number, number> = { 1100: 14, 1179: 14, 1180: 14, 1279: 14, 1280: 14, 1440: 14, 1920: 15, 2560: 16 };

function plan(viewportWidth: number, patch: Partial<StudioLayoutInput> = {}) {
  return planStudioLayout({
    viewportWidth,
    rootFontSize: ROOT_FONT[viewportWidth] ?? 14,
    stage: "shots",
    inspectorKind: "detail",
    wideStage: false,
    agentOpen: true,
    sidebarPreference: "auto",
    inspectorDrawerOpen: false,
    ...patch,
  });
}

const EDIT = { stage: "edit" } as const;
const WIDE_SHOTS = { wideStage: true } as const;

describe("planStudioLayout", () => {
  it.each(["script", "shots", "edit", "source", "assets", "materials", "settings"] as const)(
    "%s 在 768 以下只给舞台留宽，768 起仍使用桌面抽屉",
    (stage) => {
      const inspectorKind = stage === "settings" || stage === "materials" ? "none" : stage === "script" || stage === "source" ? "outline" : "detail";
      const input = { stage, inspectorKind, inspectorDrawerOpen: true } as const;
      for (const width of [375, 390, 430, 767]) {
        expect(plan(width, input)).toMatchObject({
          mode: "mobile", sidebar: "sheet", sidebarPx: 0, canExpandSidebar: false,
          leftGutter: 0, gap: 0, stagePx: width, steps: [],
          agent: "drawer", agentPx: 0, agentDrawerPx: width,
          inspector: inspectorKind === "none" ? "off" : "drawer",
          inspectorPx: 0, inspectorDocked: false, inspectorDrawerPx: width,
          bin: stage === "edit" ? "sheet" : "off", binPx: 0,
        });
      }
      expect(plan(768, input)).toMatchObject({
        mode: "drawers", sidebar: stage === "settings" ? "rail" : "full",
        gap: 8, agentDrawerPx: 340, bin: stage === "edit" ? "narrow" : "off",
      });
    },
  );

  it("移动端关闭 Agent 且没有检查器时不显示任何工具面板", () => {
    expect(plan(390, { ...EDIT, agentOpen: false, inspectorKind: "none" })).toMatchObject({
      agent: "off", inspector: "off", bin: "off",
    });
  });

  it("桌面端在不同字号下都保留 8px 边距，收起侧栏后舞台等宽", () => {
    const pref = { sidebarPreference: "rail" } as const;
    const mac = plan(1440, { ...pref, desktopChrome: "darwin" });
    const win = plan(1440, { ...pref, desktopChrome: "win32" });
    expect(mac).toMatchObject({ sidebarPx: 64, leftGutter: 8 });
    expect(win).toMatchObject({ sidebarPx: 64, leftGutter: 8 });
    expect(mac.stagePx).toBe(win.stagePx);
    for (const desktopChrome of ["darwin", "win32"] as const) {
      expect(plan(2560, { desktopChrome })).toMatchObject({ leftGutter: 8, gap: 8 });
      expect(plan(2560, { ...pref, desktopChrome })).toMatchObject({ leftGutter: 8, gap: 8 });
    }
    expect(plan(2560)).toMatchObject({ leftGutter: 9, gap: 9 });
  });

  it("各阶段有独立下限，脚本使用大纲宽度，偏好宽度按根字号缩放", () => {
    for (const [stage, min] of Object.entries({ script: 440, assets: 420, shots: 400, edit: 352, settings: 660 })) {
      expect(plan(1440, { stage: stage as StudioLayoutInput["stage"] }).stageMin).toBe(min);
    }
    expect(plan(1440, { stage: "script", inspectorKind: "outline" }).inspectorPx).toBe(290);
    expect(plan(1180, { stage: "script", inspectorKind: "outline", inspectorWidth: 480 }).inspectorPx).toBe(260);
    expect(plan(3840, { rootFontSize: 21, agentWidth: 620, inspectorWidth: 500 })).toMatchObject({agentPx: 780, inspectorPx: 720});
  });

  it("原文与 Agent 并排时优先保留阅读宽度，项目概览可按大纲宽度展开", () => {
    const source = { stage: "source", inspectorKind: "outline" } as const;
    expect(plan(1440, { ...source, agentOpen: false }).inspectorPx).toBe(290);
    expect(plan(1920, source).inspector).toBe("pref");
    expect(plan(1440, source)).toMatchObject({ inspector: "drawer", inspectorPx: 0, sidebar: "full" });
    const pinned = { ...source, sidebarPreference: "full" } as const;
    expect(plan(1180, pinned)).toMatchObject({ inspector: "drawer", inspectorPx: 0, sidebar: "full" });
    expect(plan(1180, { ...pinned, inspectorDrawerOpen: true })).toMatchObject({
      inspectorDocked: true, inspectorPx: 260, stagePx: 484,
    });
  });

  it("固定侧栏最后才让位，空间允许时回收前面的压缩", () => {
    expect(plan(1440, { ...WIDE_SHOTS, sidebarPreference: "full" })).toMatchObject({ sidebar: "full", stageWant: 400 });
    expect(plan(1280, { sidebarPreference: "full" }).steps).toEqual(["side-forced"]);
  });

  it("宽屏全部保持参考宽度，宽度随根字号缩放", () => {
    expect(plan(1920)).toMatchObject({ sidebarPx: 257, agentPx: 407, inspectorPx: 364, steps: [], mode: "columns" });
    expect(plan(2560)).toMatchObject({ sidebarPx: 274, agentPx: 434, inspectorPx: 389, stageMin: 457, steps: [] });
  });

  it("15px 字号下按实际列宽和间距让位，舞台达到下限才展开侧栏", () => {
    for (const width of [1463, 1464, 1465]) {
      const layout = plan(width, { ...EDIT, rootFontSize: 15 });
      const { sidebarPx, agentPx, inspectorPx, binPx, gap, stagePx, stageMin } = layout;
      expect(stagePx).toBe(width - sidebarPx - agentPx - inspectorPx - binPx - 6 * gap);
      expect(stagePx).toBeGreaterThanOrEqual(stageMin);
      expect(layout.sidebar).toBe(width < 1464 ? "rail" : "full");
    }
  });

  it("1440 下优先收紧各列，保留完整侧栏", () => {
    const full = { sidebar: "full", sidebarPx: 240 };
    expect(plan(1440)).toMatchObject({
      ...full, inspector: "pref", inspectorPx: 340, agent: "pref", agentPx: 380, stagePx: 440, steps: [],
    });
    expect(plan(1440, { stage: "script", inspectorKind: "outline" })).toMatchObject({
      ...full, inspector: "pref", inspectorPx: 290, agent: "pref", agentPx: 380, stagePx: 490, steps: [],
    });
    expect(plan(1440, EDIT)).toMatchObject({
      ...full, inspector: "pref", inspectorPx: 340, agent: "min", agentPx: 340,
      bin: "narrow", binPx: 64, stagePx: 408, steps: ["agent-min", "bin-narrow"],
    });
  });

  it("收紧各列仍低于下限时收起侧栏，再按期望宽度回收空间", () => {
    const rail = { sidebar: "rail", sidebarPx: 56 };
    expect(plan(1280, EDIT)).toMatchObject({
      ...rail, inspector: "min", inspectorPx: 320, agent: "pref", agentPx: 380,
      bin: "narrow", binPx: 64, stagePx: 412, steps: ["inspector-min", "bin-narrow", "side"],
    });
    expect(plan(1280)).toMatchObject({
      ...rail, inspector: "pref", inspectorPx: 340, agent: "pref", agentPx: 380, stagePx: 464, steps: ["side"],
    });
    expect(plan(1180)).toMatchObject({ steps: ["agent-min", "side"], inspector: "pref", stagePx: 404 });
  });

  it("16:9 分镜以 560 驱动列宽收紧，侧栏和抽屉只看舞台下限", () => {
    const tight = { inspector: "min", inspectorPx: 320, agent: "min", agentPx: 340, stageWant: 560 };
    expect(plan(1440, WIDE_SHOTS)).toMatchObject({
      ...tight, sidebar: "full", sidebarPx: 240, stagePx: 500, steps: ["inspector-min", "agent-min"],
    });
    expect(plan(1280, WIDE_SHOTS)).toMatchObject({
      ...tight, sidebar: "rail", sidebarPx: 56, stagePx: 524, steps: ["inspector-min", "agent-min", "side"],
    });
    const narrow = plan(1180, WIDE_SHOTS);
    expect(narrow.stagePx).toBeLessThan(560);
    expect(narrow.stagePx).toBeGreaterThanOrEqual(400);
    expect(narrow.inspector).toBe("min");
  });

  it("手动收起不记作让位，可以固定展开时允许展开", () => {
    const manual = { sidebarPreference: "rail" } as const;
    expect(plan(1440, manual)).toMatchObject({ sidebar: "rail", steps: [], canExpandSidebar: true });
    expect(plan(1440, { ...manual, ...WIDE_SHOTS })).toMatchObject({ stageWant: 560, canExpandSidebar: true });
    expect(plan(1440, { ...manual, ...EDIT })).toMatchObject({ steps: ["inspector-min"], canExpandSidebar: true });
  });

  it("1280 断点：只有视口小于 1280 且舞台仍低于下限时，检查器才改为推开式抽屉", () => {
    // 素材库收窄后可让舞台低于期望宽度，保留剪辑检查器。
    expect(plan(1180, EDIT)).toMatchObject({ inspector: "min", bin: "narrow", stagePx: 352 });
    expect(plan(1200, EDIT)).toMatchObject({ inspector: "min", bin: "narrow", stagePx: 372 });
    // 1279 剪辑：回收后舞台 411 已够，检查器保持占列
    expect(plan(1279, EDIT)).toMatchObject({ inspector: "min", stagePx: 411 });
    // 同样不足的布局（放大根字号），1279 收抽屉，1280 起不再收抽屉
    expect(plan(1279, { ...EDIT, rootFontSize: 16 }).inspector).toBe("drawer");
    expect(plan(1280, { ...EDIT, rootFontSize: 16 }).inspector).toBe("min");
  });

  it("推开式抽屉打开后按收窄宽度占列，侧栏、Agent、素材库同时让位，舞台不低于下限", () => {
    const opened = plan(1279, { ...EDIT, rootFontSize: 16, inspectorDrawerOpen: true });
    expect(opened).toMatchObject({
      inspector: "drawer",
      inspectorDocked: true,
      inspectorPx: 366,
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
      for (const stage of [{}, EDIT, WIDE_SHOTS, { inspectorKind: "none" as const }]) {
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
