/// <reference types="node" />
import { ESLint } from "eslint";
import tseslint from "typescript-eslint";
import { beforeAll, describe, expect, it } from "vitest";

// 加载真实的 eslint.config.js，只关掉类型信息：夹具文件不在 TS 工程里，类名守卫也不需要类型。
const eslint = new ESLint({
  overrideConfig: [{ files: ["**/*.{ts,tsx}"], ...tseslint.configs.disableTypeChecked }],
});

const GUARD_MESSAGE = {
  motion: "禁用 motion-safe: / motion-reduce: 前缀",
  scroll: "滚动容器（overflow-auto",
};

async function guardReports(code: string, filePath: string) {
  const [result] = await eslint.lintText(code, { filePath });
  return result.messages
    .filter((m) => m.ruleId === "no-restricted-syntax")
    .map((m) => m.message);
}

const literalFixture = (className: string) => `export const cls = ${JSON.stringify(className)};\n`;

const SOURCE_FILES = [
  "src/lint-fixture/Fixture.tsx",
  "src/components/ui/fixture.tsx",
  "src/components/shared/page-shell/PageShell.tsx",
  "src/actions/fixture.tsx",
  "src/hooks/useModelCapabilities.ts",
  "src/components/layout/ToastOverlay.tsx",
];

const LAYOUT_GUARDS = {
  viewportHeight: { code: literalFixture("min-h-0 h-screen"), message: "禁止视口高度" },
  fixedOverlay: { code: literalFixture("fixed inset-0 bg-scrim"), message: "禁止手写 fixed inset-0 浮层" },
  scrollHeight: {
    code: "export const height = (el: HTMLElement) => el.scrollHeight;\n",
    message: "禁止读写 scrollHeight",
  },
  breakpoint: { code: literalFixture("flex md:grid"), message: "业务组件禁用视口断点前缀" },
  arbitraryMinBreakpoint: {
    code: literalFixture("min-[640px]:grid"),
    message: "业务组件禁用视口断点前缀",
  },
  arbitraryMaxBreakpoint: {
    code: literalFixture("max-[48rem]:hidden"),
    message: "业务组件禁用视口断点前缀",
  },
  maxNamedBreakpoint: {
    code: literalFixture("max-md:hidden"),
    message: "业务组件禁用视口断点前缀",
  },
  arbitraryMediaWidthBreakpoint: {
    code: literalFixture("[@media(min-width:640px)]:grid"),
    message: "业务组件禁用视口断点前缀",
  },
  rawZIndex: { code: literalFixture("relative z-10"), message: "调用处不写数值层级" },
  arbitraryZIndex: { code: literalFixture("hover:z-[60]"), message: "调用处不写数值层级" },
  rawDuration: { code: literalFixture("transition-colors duration-150"), message: "时长与缓动只用 token" },
  rawEase: { code: literalFixture("transition-opacity ease-in-out"), message: "时长与缓动只用 token" },
  toastPrimitive: {
    code: `import { toast } from "@/components/ui/toast";\nexport const t = toast;\n`,
    message: "全局提示统一用 useAppStore 的 pushToast",
  },
  toastPrimitiveRelative: {
    code: `import { toast } from "../ui/toast";\nexport const t = toast;\n`,
    message: "全局提示统一用 useAppStore 的 pushToast",
  },
  toastPrimitiveReexport: {
    code: `export { toast } from "@/components/ui/toast";\n`,
    message: "全局提示统一用 useAppStore 的 pushToast",
  },
};
type LayoutGuard = keyof typeof LAYOUT_GUARDS;
const ALL_LAYOUT_GUARDS = Object.keys(LAYOUT_GUARDS) as LayoutGuard[];

const except = (...skipped: LayoutGuard[]) => ALL_LAYOUT_GUARDS.filter((g) => !skipped.includes(g));

const LAYOUT_ENFORCED: Record<string, LayoutGuard[]> = {
  "src/lint-fixture/Fixture.tsx": ALL_LAYOUT_GUARDS,
  "src/components/ui/fixture.tsx": [
    "viewportHeight",
    "toastPrimitive",
    "toastPrimitiveRelative",
    "toastPrimitiveReexport",
  ],
  "src/components/shared/page-shell/PageShell.tsx": except(
    "breakpoint",
    "arbitraryMinBreakpoint",
    "arbitraryMaxBreakpoint",
    "maxNamedBreakpoint",
    "arbitraryMediaWidthBreakpoint",
  ),
  "src/actions/fixture.tsx": ALL_LAYOUT_GUARDS,
  "src/hooks/useModelCapabilities.ts": ALL_LAYOUT_GUARDS,
  "src/components/layout/ToastOverlay.tsx": except("toastPrimitive", "toastPrimitiveRelative", "toastPrimitiveReexport"),
};

const VIOLATIONS: Array<[keyof typeof GUARD_MESSAGE, string]> = [
  ["motion", "size-4 motion-safe:animate-spin"],
  ["motion", "motion-reduce:transition-none"],
  ["motion", "hover:motion-safe:scale-105"],
  ["scroll", "min-h-0 flex-1 overflow-y-auto"],
  ["scroll", "overflow-auto"],
  ["scroll", "flex overflow-x-scroll"],
  ["scroll", "@md/canvas:overflow-y-auto"],
];

const ALLOWED = [
  "size-4 animate-spin",
  "relative min-h-0 flex-1 overflow-y-auto",
  "absolute inset-x-0 overflow-auto",
  "sticky top-0 max-h-48 overflow-y-auto",
  "overflow-hidden",
  "overflow-x-hidden",
  "relative overflow-y-auto [scrollbar-gutter:stable]",
  "relative overflow-y-auto scrollbar-gutter-stable",
  "relative overflow-x-auto scrollbar-none",
  "relative overflow-y-auto scrollbar-thin",
  "relative overflow-y-auto [&::-webkit-scrollbar]:w-1",
  "relative overflow-y-auto [&::-webkit-scrollbar-thumb]:rounded-full",
  "[&>svg]:size-4",
  "@md:grid @min-[480px]/player:py-1",
  "motion-path-fixture",
  "relative z-sticky",
  "transition-colors duration-fast ease-emphasized",
  "backdrop-blur-0",
  "bg-popover/80 backdrop-blur-sm",
  "glass-surface",
];

describe("类名守卫", () => {
  // 首次计算配置要加载全部插件，单独预热，不计入各条用例的超时。
  beforeAll(async () => {
    await eslint.calculateConfigForFile("src/lint-fixture/Fixture.tsx");
  }, 60_000);

  describe.each(SOURCE_FILES)("%s 的全部守卫与 @shadcn/lint", (filePath) => {
    it("按所在配置块拦截动效/滚动/丢弃刷新/布局守卫并放行白名单类名", async () => {
      const violationLines = [
        ...VIOLATIONS.map(([, cls], i) => `export const vl${i} = ${JSON.stringify(cls)};`),
        ...VIOLATIONS.map(([, cls], i) => `export const vt${i} = (extra: string) => \`${cls} \${extra}\`;`),
      ];
      const [violationResult] = await eslint.lintText(`${violationLines.join("\n")}\n`, { filePath });
      const byLine = new Map<number, string[]>();
      for (const msg of violationResult.messages) {
        if (msg.ruleId !== "no-restricted-syntax") continue;
        const list = byLine.get(msg.line) ?? [];
        list.push(msg.message);
        byLine.set(msg.line, list);
      }
      VIOLATIONS.forEach(([guard, cls], idx) => {
        expect(byLine.get(idx + 1) ?? [], `${filePath} literal ${cls}`).toContainEqual(
          expect.stringContaining(GUARD_MESSAGE[guard]),
        );
        expect(byLine.get(VIOLATIONS.length + idx + 1) ?? [], `${filePath} template ${cls}`).toContainEqual(
          expect.stringContaining(GUARD_MESSAGE[guard]),
        );
      });

      const allowedLiteral = ALLOWED.map((c, i) => `export const a${i} = ${JSON.stringify(c)};`).join("\n");
      const allowedTemplate = ALLOWED.map((c, i) => `export const t${i} = (x: string) => \`${c} \${x}\`;`).join("\n");
      expect(await guardReports(`${allowedLiteral}\n${allowedTemplate}\n`, filePath)).toEqual([]);

      const refreshCode = `declare const store: { refreshProject(): Promise<void> };\nstore.refreshProject();\n`;
      expect(await guardReports(refreshCode, filePath)).toEqual([
        expect.stringContaining("不要丢弃 refreshProject 的结算值"),
      ]);

      for (const guard of ALL_LAYOUT_GUARDS) {
        const { code, message } = LAYOUT_GUARDS[guard];
        const reported = (await guardReports(code, filePath)).some((m) => m.includes(message));
        expect(reported, `${filePath} -> ${guard}`).toBe(LAYOUT_ENFORCED[filePath].includes(guard));
      }
      const rawColorCode = `import { cn } from "cn";\nexport const cls = cn("bg-red-500");\n`;
      const [result] = await eslint.lintText(rawColorCode, { filePath });
      expect(result.messages.map((m) => m.ruleId)).toContain("shadcn/no-raw-colors");
    });
  });

  it("局部 WebKit 滚动条选择器在真实 JSX 中放行，而视口断点（md: / min-[...]: / max-[...]:）仍被拦截", async () => {
    const allowedJsx = [
      `export const Scroller = () => (`,
      `  <div className="relative overflow-y-auto [&::-webkit-scrollbar]:w-1 [&::-webkit-scrollbar-thumb]:rounded-full">ok</div>`,
      `);`,
      "",
    ].join("\n");
    const [allowedRes] = await eslint.lintText(allowedJsx, { filePath: "src/lint-fixture/Fixture.tsx" });
    expect(
      allowedRes.messages.filter((m) => m.ruleId === "no-restricted-syntax" || m.ruleId?.startsWith("shadcn/")),
    ).toEqual([]);

    const deniedJsx = [
      `export const Responsive = () => (`,
      `  <div className="flex md:grid min-[640px]:flex max-[48rem]:hidden [@media(min-width:640px)]:grid">bad</div>`,
      `);`,
      "",
    ].join("\n");
    expect(await guardReports(deniedJsx, "src/lint-fixture/Fixture.tsx")).toContainEqual(
      expect.stringContaining("业务组件禁用视口断点前缀"),
    );
  });

  it("shadcn/no-restyle 放行语义色/阴影/磨砂/排版与设计系统工具类，拦截 black/white 与任意滤镜透明度及间距形状改写", async () => {
    const allowedCode = [
      `import { Button } from "@/components/ui/button";`,
      `export const Demo = () => (`,
      `  <Button className="bg-card text-muted-foreground border-border shadow-sm shadow-overlay backdrop-blur-sm text-sm font-medium font-black hover:font-black num display-serif">ok</Button>`,
      `);`,
      "",
    ].join("\n");
    const [allowedRes] = await eslint.lintText(allowedCode, { filePath: "src/lint-fixture/Fixture.tsx" });
    expect(allowedRes.messages.filter((m) => m.ruleId?.startsWith("shadcn/"))).toEqual([]);

    // 预留的语义表面/玻璃工具类在 CSS 定义落地前即应通过 no-restyle 契约（不报 no-restyle）。
    const futureSurfaceCode = [
      `import { Button } from "@/components/ui/button";`,
      `export const GlassDemo = () => (`,
      `  <Button className="glass-surface surface-raised">ok</Button>`,
      `);`,
      "",
    ].join("\n");
    const [futureSurfaceRes] = await eslint.lintText(futureSurfaceCode, {
      filePath: "src/lint-fixture/Fixture.tsx",
    });
    expect(futureSurfaceRes.messages.filter((m) => m.ruleId === "shadcn/no-restyle")).toEqual([]);

    const fixedColorCode = [
      `import { Button } from "@/components/ui/button";`,
      `export const FixedColorBad = () => (`,
      `  <Button className="bg-black text-white border-black bg-white hover:bg-black/50 text-white/80">bad</Button>`,
      `);`,
      "",
    ].join("\n");
    const [fixedColorRes] = await eslint.lintText(fixedColorCode, { filePath: "src/lint-fixture/Fixture.tsx" });
    const fixedColorRestyle = fixedColorRes.messages.filter((m) => m.ruleId === "shadcn/no-restyle");
    expect(fixedColorRestyle).toHaveLength(6);
    for (const cls of ["bg-black", "text-white", "border-black", "bg-white", "hover:bg-black/50", "text-white/80"]) {
      expect(fixedColorRestyle.map((m) => m.message)).toContainEqual(expect.stringContaining(`"${cls}"`));
    }

    const arbitraryEffectsCode = [
      `import { Button } from "@/components/ui/button";`,
      `export const EffectsBad = () => (`,
      `  <Button className="opacity-0 blur-3xl invert">bad</Button>`,
      `);`,
      "",
    ].join("\n");
    const [effectsRes] = await eslint.lintText(arbitraryEffectsCode, {
      filePath: "src/lint-fixture/Fixture.tsx",
    });
    const effectsRestyle = effectsRes.messages.filter((m) => m.ruleId === "shadcn/no-restyle");
    expect(effectsRestyle).toHaveLength(3);
    for (const cls of ["opacity-0", "blur-3xl", "invert"]) {
      expect(effectsRestyle.map((m) => m.message)).toContainEqual(expect.stringContaining(`"${cls}"`));
    }

    const deniedCode = [
      `import { Button } from "@/components/ui/button";`,
      `export const Bad = () => (`,
      `  <Button className="bg-red-500 p-4 rounded-full" style={{ color: "red" }}>bad</Button>`,
      `);`,
      "",
    ].join("\n");
    const [deniedRes] = await eslint.lintText(deniedCode, { filePath: "src/lint-fixture/Fixture.tsx" });
    const ruleIds = deniedRes.messages.map((m) => m.ruleId);
    expect(ruleIds).toContain("shadcn/no-raw-colors");
    expect(ruleIds).toContain("shadcn/no-inline-styles");
    expect(ruleIds).toContain("shadcn/no-restyle");
  });

  it("原生 textarea 只在原语目录放行", async () => {
    const code = "export const Editor = () => <textarea aria-label=\"x\" />;\n";
    expect(await guardReports(code, "src/lint-fixture/Fixture.tsx")).toEqual([
      expect.stringContaining("多行输入用 components/ui/textarea 的 Textarea"),
    ]);
    expect(await guardReports(code, "src/components/ui/fixture.tsx")).toEqual([]);
  });

  it("原语目录不得依赖业务模块", async () => {
    const code = [
      `import { API } from "@/api";`,
      `import { useAppStore } from "@/stores/app-store";`,
      `import { PageShell } from "@/components/shared/page-shell/PageShell";`,
      `import { Button } from "@/components/ui/button";`,
      `import { useTranslation } from "react-i18next";`,
      `import { Dialog } from "./dialog";`,
      `import { useConfigStore } from "../../stores/config-store";`,
      `import { DetailPane } from "../shared/master-detail/DetailPane";`,
      `import { useProjectsStore } from "./../../stores/projects-store";`,
      `import { useTasksStore } from "@/components/ui/../../stores/tasks-store";`,
      `export const all = [API, useAppStore, PageShell, Button, useTranslation, Dialog, useConfigStore, DetailPane, useProjectsStore, useTasksStore];`,
      "",
    ].join("\n");
    const [result] = await eslint.lintText(code, { filePath: "src/components/ui/fixture.tsx" });
    const restricted = result.messages.filter((m) => m.ruleId === "no-restricted-imports").map((m) => m.line);
    expect(restricted).toEqual([1, 2, 3, 7, 8, 9, 10]);
  });

  it("测试文件不受布局守卫、类名守卫与 @shadcn/lint 约束", async () => {
    const code = `import { cn } from "cn";\nit("x", () => { expect(cn("bg-red-500 h-screen fixed inset-0 md:grid overflow-y-auto motion-safe:animate-spin")).toBeTruthy(); });\n`;
    const [result] = await eslint.lintText(code, { filePath: "src/lint-fixture/Fixture.test.tsx" });
    expect(result.messages.filter((m) => m.ruleId === "no-restricted-syntax" || m.ruleId?.startsWith("shadcn/"))).toEqual([]);
  });
});
