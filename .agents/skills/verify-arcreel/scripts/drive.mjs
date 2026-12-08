#!/usr/bin/env node
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, readFileSync, realpathSync, statSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, isAbsolute, join, relative, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { measureContrast, scanTextLeaks } from "./probes.mjs";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../../../..");
const { chromium, expect } = createRequire(join(ROOT, "frontend/package.json"))("@playwright/test");
const { inspectLayout } = await import(pathToFileURL(join(ROOT, "frontend/e2e/support/layout-probe.ts")).href);

const DESKTOP = ["1280x800", "1440x900", "1920x1080", "2560x1440"];
const SPOT_4K = "3840x2160";
const NARROW = "1024x768";
const THEMES = ["light", "dark"];
const EPISODE = { title: "雨夜重逢", body: "雨停了。她推开门，看见他站在路灯下。" };

const { values: args } = parseArgs({
  options: {
    "data-dir": { type: "string" },
    "evidence-dir": { type: "string" },
    themes: { type: "string", default: THEMES.join(",") },
    viewports: { type: "string", default: [...DESKTOP, SPOT_4K].join(",") },
    "no-narrow": { type: "boolean", default: false },
    project: { type: "string" },
    password: { type: "string", default: "arcreel-local-verify" },
    "max-contrast-targets": { type: "string", default: "600" },
  },
});
if (!args["data-dir"]) {
  console.error("用法：node drive.mjs --data-dir <DATA_DIR> [--evidence-dir <DIR>] [--themes light,dark] [--viewports 1280x800,...] [--project <name>]");
  process.exit(2);
}
const dataDir = realpathSync(resolve(args["data-dir"]));
const state = JSON.parse(readFileSync(join(dataDir, "instance.json"), "utf-8"));
const BASE = state.base_url;
const runId = new Date().toISOString().replace(/[:.]/g, "-");
const evidenceDir = resolve(args["evidence-dir"] ?? join(tmpdir(), `verify-arcreel-evidence-${runId}`));
const real = (path) => (existsSync(path) ? realpathSync(path) : join(real(dirname(path)), relative(dirname(path), path)));
const within = (parent, child) => {
  const rel = relative(real(parent), real(child));
  return rel === "" || (!rel.startsWith("..") && !isAbsolute(rel));
};
const gitIgnored = (path) => {
  try {
    execFileSync("git", ["check-ignore", "-q", path], { cwd: ROOT });
    return true;
  } catch {
    return false;
  }
};
if (within(dataDir, evidenceDir) || (within(ROOT, evidenceDir) && !gitIgnored(evidenceDir))) {
  console.error(`证据目录须位于数据根之外，且不能是仓库内会被 git 跟踪的路径：${evidenceDir}`);
  process.exit(2);
}
mkdirSync(evidenceDir, { recursive: true });

const report = { base_url: BASE, data_dir: dataDir, evidence_dir: evidenceDir, run_id: runId, seed: null, theme_persistence: [], cells: [], narrow: [], findings: [] };
const finding = (where, kind, detail) => report.findings.push({ where, kind, detail });
const size = (name) => {
  const [width, height] = name.split("x").map(Number);
  return { width, height };
};
const shot = (path) => {
  const file = join(evidenceDir, path);
  mkdirSync(dirname(file), { recursive: true });
  return file;
};

const browser = await chromium.launch();

async function newPage(viewport, theme, where, { presetTheme = true } = {}) {
  const context = await browser.newContext({
    viewport,
    locale: "zh-CN",
    timezoneId: "Asia/Shanghai",
    colorScheme: theme,
    reducedMotion: "reduce",
  });
  if (state.auth_enabled) {
    const token = await (await fetch(`${BASE}/api/v1/auth/token`, {
      method: "POST",
      body: new URLSearchParams({ username: state.username, password: args.password }),
    })).json();
    await context.addInitScript((value) => window.localStorage.setItem("arcreel_auth_token", value), token.access_token);
  }
  if (presetTheme) await context.addInitScript((value) => window.localStorage.setItem("arcreel_theme", value), theme);
  const page = await context.newPage();
  const errors = [];
  page.on("response", (r) => r.status() >= 400 && errors.push(`HTTP ${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`));
  page.on("pageerror", (e) => errors.push(`pageerror ${e.message.slice(0, 200)}`));
  page.on("console", (m) => m.type() === "error" && !m.text().startsWith("Failed to load resource") && errors.push(`console ${m.text().slice(0, 200)}`));
  return { context, page, errors, where };
}

async function settle(page) {
  await page.evaluate(async () => {
    await document.fonts.ready;
    const finite = document
      .getAnimations()
      .filter((a) => a.playState === "running" && a.effect?.getComputedTiming().iterations !== Infinity);
    await Promise.race([Promise.all(finite.map((a) => a.finished.catch(() => {}))), new Promise((r) => setTimeout(r, 3000))]);
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  });
}

function onboardingSeen(page) {
  return page
    .waitForResponse((r) => new URL(r.url()).pathname === "/api/v1/onboarding/status", { timeout: 15_000 })
    .then((r) => r.json())
    .then((body) => body.seen, () => null);
}

const ONBOARDING = {
  name: "onboarding",
  main: (page) => page.locator(".driver-popover"),
  cta: (page) => page.locator(".driver-popover").getByRole("button", { name: "下一步" }),
};

async function openLobbySkippingOnboarding(page) {
  const status = onboardingSeen(page);
  await page.goto(`${BASE}/app/projects`);
  const seen = await status;
  await page.getByRole("button", { name: "新建项目" }).first().waitFor();
  if (seen === false) {
    const popover = page.locator(".driver-popover");
    await ONBOARDING.cta(page).waitFor();
    report.seed_overlays = [await capture(page, "seed", ONBOARDING, size("1440x900"), "seed")];
    await popover.getByRole("button", { name: "跳过" }).click();
    await popover.waitFor({ state: "hidden" });
    return true;
  }
  return false;
}

function findFile(dir, needle, depth = 4) {
  if (depth < 0 || !existsSync(dir)) return null;
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    const info = statSync(path);
    if (info.isDirectory()) {
      const hit = findFile(path, needle, depth - 1);
      if (hit) return hit;
    } else if (info.size < 2_000_000 && readFileSync(path, "utf-8").includes(needle)) {
      return path;
    }
  }
  return null;
}

async function seed() {
  const { context, page, errors } = await newPage(size("1440x900"), "light", "seed");
  const steps = [];
  const step = async (name) => {
    await settle(page);
    const file = shot(`seed/${String(steps.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file });
    steps.push({ name, url: page.url(), screenshot: relative(evidenceDir, file) });
  };
  const skipped = await openLobbySkippingOnboarding(page);
  await step(skipped ? "lobby-after-onboarding-skip" : "lobby");

  await page.getByRole("button", { name: "新建项目" }).first().click();
  const wizard = page.getByRole("dialog", { name: "新建项目" });
  const title = `验收项目 ${runId.slice(5, 16)}`;
  await wizard.getByRole("textbox", { name: "项目标题" }).fill(title);
  for (const name of [/旁白\/解说/, /分镜图生视频/]) {
    const radio = wizard.getByRole("radio", { name });
    await radio.locator("..").click();
    await expect(radio).toBeChecked();
  }
  await expect(wizard.getByRole("button", { name: "下一步" })).toBeEnabled();
  await step("wizard-basics");
  await wizard.getByRole("button", { name: "下一步" }).click();
  await wizard.getByRole("button", { name: "创建项目" }).click();
  await page.waitForURL(/\/app\/projects\/[^/]+$/);
  const project = new URL(page.url()).pathname.split("/").pop();
  await page.getByRole("heading", { name: new RegExp(title) }).waitFor();
  await step("overview-created");

  await page.getByRole("button", { name: "添加一集" }).click();
  await page.getByRole("menuitem", { name: "新建一集" }).click();
  const episodeDialog = page.getByRole("dialog", { name: "新建一集" });
  await episodeDialog.getByRole("textbox", { name: "标题" }).fill(EPISODE.title);
  await episodeDialog.getByRole("textbox", { name: /集原文/ }).fill(EPISODE.body);
  await step("episode-dialog");
  await episodeDialog.getByRole("button", { name: "新建" }).click();
  await page.waitForURL(/\/episodes\/1$/);
  await page.getByText(EPISODE.body).waitFor();
  await step("episode-created");

  await page.reload();
  const shows = (locator) => locator.first().waitFor({ timeout: 15_000 }).then(() => true, () => false);
  const persisted = {
    episode_title: await shows(page.getByText(EPISODE.title)),
    episode_body: await shows(page.getByText(EPISODE.body)),
  };
  await page.goto(`${BASE}/app/projects`);
  persisted.lobby_card = await shows(page.getByText(title));
  await step("lobby-after-reload");
  const projectDir = join(dataDir, "data", "projects", project);
  const projectJson = join(projectDir, "project.json");
  persisted.disk_project_title = existsSync(projectJson) && readFileSync(projectJson, "utf-8").includes(title);
  const bodyFile = findFile(projectDir, EPISODE.body);
  persisted.disk_episode_body = bodyFile ? relative(dataDir, bodyFile) : false;
  for (const [key, ok] of Object.entries(persisted)) if (!ok) finding("seed", "persistence", `${key} 未回读到`);

  for (const e of errors) finding("seed", "network_or_console", e);
  report.seed = { project, title, onboarding_skipped: skipped, persisted, steps, errors };
  await context.close();
  return project;
}

async function themePersistence(theme) {
  const { context, page, errors } = await newPage(size("1440x900"), theme === "dark" ? "light" : "dark", `theme-${theme}`, { presetTheme: false });
  await page.goto(`${BASE}/app/settings?section=general`);
  const label = theme === "dark" ? "深色" : "浅色";
  await page.getByRole("combobox", { name: "主题" }).click();
  await page.getByRole("option", { name: label }).click();
  const applied = await page.evaluate(() => document.documentElement.classList.contains("dark"));
  await page.reload();
  await page.getByRole("combobox", { name: "主题" }).waitFor();
  const stored = await page.evaluate(() => window.localStorage.getItem("arcreel_theme"));
  const afterReload = await page.evaluate(() => document.documentElement.classList.contains("dark"));
  const file = shot(`theme/${theme}-settings.png`);
  await settle(page);
  await page.screenshot({ path: file });
  const ok = applied === (theme === "dark") && afterReload === (theme === "dark") && stored === theme;
  if (!ok) finding(`theme-${theme}`, "theme_persistence", { applied, afterReload, stored });
  for (const e of errors) finding(`theme-${theme}`, "network_or_console", e);
  report.theme_persistence.push({ theme, ok, applied_dark: applied, reload_dark: afterReload, stored, screenshot: relative(evidenceDir, file) });
  await context.close();
}

function screens(project) {
  return [
    {
      name: "lobby",
      open: (page) => page.goto(`${BASE}/app/projects`),
      main: (page) => page.getByRole("list", { name: "项目" }),
      cta: (page) => page.getByRole("button", { name: "新建项目" }).first(),
    },
    {
      name: "create-wizard",
      open: async (page) => {
        await page.getByRole("button", { name: "新建项目" }).first().click();
        await page.getByRole("dialog", { name: "新建项目" }).getByRole("textbox", { name: "项目标题" }).waitFor();
      },
      main: (page) => page.getByRole("dialog", { name: "新建项目" }),
      cta: (page) => page.getByRole("dialog", { name: "新建项目" }).getByRole("button", { name: "下一步" }),
      close: async (page) => {
        await page.getByRole("dialog", { name: "新建项目" }).getByRole("button", { name: "取消" }).click();
        await page.getByRole("dialog", { name: "新建项目" }).waitFor({ state: "hidden" });
      },
    },
    {
      name: "overview",
      open: (page) => page.goto(`${BASE}/app/projects/${project}`),
      main: (page) => page.getByRole("textbox", { name: "梗概" }),
      cta: (page) => page.getByRole("button", { name: "添加一集" }),
      sidebar: true,
    },
    {
      name: "episode-menu",
      open: async (page) => {
        await page.getByRole("button", { name: "添加一集" }).click();
        await page.getByRole("menuitem", { name: "新建一集" }).waitFor();
      },
      main: (page) => page.getByRole("menu"),
      cta: (page) => page.getByRole("menuitem", { name: "新建一集" }),
      close: async (page) => {
        await page.keyboard.press("Escape");
        await page.getByRole("menu").waitFor({ state: "hidden" });
      },
    },
    {
      name: "episode-dialog",
      open: async (page) => {
        await page.getByRole("button", { name: "添加一集" }).click();
        await page.getByRole("menuitem", { name: "新建一集" }).click();
        await page.getByRole("dialog", { name: "新建一集" }).waitFor();
      },
      main: (page) => page.getByRole("dialog", { name: "新建一集" }),
      cta: (page) => page.getByRole("dialog", { name: "新建一集" }).getByRole("button", { name: "新建" }),
      close: async (page) => {
        await page.getByRole("dialog", { name: "新建一集" }).getByRole("button", { name: "取消" }).click();
        await page.getByRole("dialog", { name: "新建一集" }).waitFor({ state: "hidden" });
      },
    },
    {
      name: "episode",
      open: (page) => page.goto(`${BASE}/app/projects/${project}/episodes/1`),
      main: (page) => page.getByText(EPISODE.body).first(),
      cta: (page) => page.getByRole("button", { name: "AI 规划" }),
    },
  ];
}

async function foldMetrics(page, locator, viewport) {
  const box = await locator.boundingBox();
  if (!box) return { visible: false };
  const inside = box.x >= -1 && box.y >= -1 && box.x + box.width <= viewport.width + 1 && box.y + box.height <= viewport.height + 1;
  const hittable = await locator.evaluate((el) => {
    const r = el.getBoundingClientRect();
    const top = document.elementsFromPoint(r.left + r.width / 2, r.top + r.height / 2)[0];
    return Boolean(top && (el === top || el.contains(top) || top.contains(el)));
  });
  return { visible: true, inside, hittable, box: Object.fromEntries(Object.entries(box).map(([k, v]) => [k, Math.round(v)])) };
}

async function capture(page, cell, screen, viewport, prefix) {
  await settle(page);
  const file = shot(`${prefix}/${screen.name}.png`);
  const png = await page.screenshot({ path: file });
  const layout = await page.evaluate(inspectLayout);
  const main = await foldMetrics(page, screen.main(page), viewport);
  const cta = await foldMetrics(page, screen.cta(page), viewport);
  const leaks = await page.evaluate(scanTextLeaks);
  const contrast = await page.evaluate(measureContrast, { png: png.toString("base64"), maxTargets: Number(args["max-contrast-targets"]) });
  const textFails = contrast.text.filter((t) => t.ratio < t.required);
  const controlFails = contrast.controls.filter((c) => c.ratio < c.required);
  const where = `${cell}/${screen.name}`;
  const docOverflowX = layout.documentScrollWidth > layout.viewportWidth;
  const metrics = {
    screen: screen.name,
    screenshot: relative(evidenceDir, file),
    main_above_fold: main.visible && main.inside,
    cta_above_fold: cta.visible && cta.inside,
    cta_hittable: Boolean(cta.hittable),
    doc_overflow_x: docOverflowX,
    clipped: layout.clipped.length,
    stray_scroll_x: layout.strayScrollX.length,
    leaks: leaks.length,
    text_checked: contrast.text.length,
    text_contrast_fail: textFails.length,
    min_text_ratio: contrast.text.reduce((m, t) => Math.min(m, t.ratio), Infinity),
    controls_checked: contrast.controls.length,
    control_contrast_fail: controlFails.length,
    main,
    cta,
  };
  if (!metrics.main_above_fold) finding(where, "main_below_fold", main);
  if (!metrics.cta_above_fold || !metrics.cta_hittable) finding(where, "cta_not_operable_above_fold", cta);
  if (docOverflowX) finding(where, "doc_overflow_x", { scrollWidth: layout.documentScrollWidth, viewport: layout.viewportWidth });
  for (const c of layout.clipped) finding(where, "clipped", c);
  for (const s of layout.strayScrollX) finding(where, "stray_scroll_x", s);
  for (const l of leaks) finding(where, "ui_leak", l);
  for (const t of textFails) finding(where, "text_contrast", t);
  for (const c of controlFails) finding(where, "control_contrast", c);
  if (screen.sidebar) {
    const collapsed = await page.getByRole("button", { name: "展开侧栏" }).isVisible();
    metrics.sidebar = collapsed ? "collapsed" : "expanded";
    if (collapsed) finding(where, "sidebar_collapsed_on_desktop", viewport);
  }
  writeFileSync(shot(`${prefix}/${screen.name}.json`), JSON.stringify({ metrics, layout, leaks, contrast }, null, 2));
  return metrics;
}

async function runCell(project, theme, vpName) {
  const viewport = size(vpName);
  const cell = `${theme}/${vpName}`;
  const { context, page, errors } = await newPage(viewport, theme, cell);
  const result = { theme, viewport: vpName, spot_check: vpName === SPOT_4K, screens: [], errors };
  const status = onboardingSeen(page);
  try {
    for (const screen of screens(project)) {
      await screen.open(page);
      if (screen.name === "lobby" && (await status) !== true) finding(cell, "onboarding_not_seen", { seen: await status });
      await screen.main(page).waitFor();
      await screen.cta(page).waitFor();
      const dark = await page.evaluate(() => document.documentElement.classList.contains("dark"));
      if (dark !== (theme === "dark")) finding(`${cell}/${screen.name}`, "theme_not_applied", { dark });
      result.screens.push(await capture(page, cell, screen, viewport, cell));
      if (screen.close) await screen.close(page);
    }
  } catch (error) {
    finding(cell, "drive_failed", String(error).slice(0, 400));
    await page.screenshot({ path: shot(`${cell}/drive-failure.png`) }).catch(() => {});
  }
  for (const e of errors) finding(cell, "network_or_console", e);
  report.cells.push(result);
  await context.close();
}

async function runNarrow(project, theme) {
  const viewport = size(NARROW);
  const cell = `${theme}/${NARROW}-narrow`;
  const { context, page, errors } = await newPage(viewport, theme, cell);
  const probe = { theme, viewport: NARROW, checks: {}, screenshots: [] };
  const record = async (name) => {
    await settle(page);
    const file = shot(`${cell}/${name}.png`);
    await page.screenshot({ path: file });
    probe.screenshots.push(relative(evidenceDir, file));
  };
  try {
    await page.goto(`${BASE}/app/projects`);
    const create = page.getByRole("button", { name: "新建项目" }).first();
    await create.waitFor();
    probe.checks.lobby_cta_operable = (await foldMetrics(page, create, viewport)).hittable === true;
    await create.click({ trial: true });
    probe.checks.lobby_no_overflow_x = (await page.evaluate(inspectLayout)).documentScrollWidth <= viewport.width;
    await record("lobby");

    await page.goto(`${BASE}/app/projects/${project}`);
    const expand = page.getByRole("button", { name: "展开侧栏" });
    await page.getByRole("button", { name: "添加一集" }).or(expand).first().waitFor();
    probe.checks.sidebar_auto_collapsed = await expand.isVisible();
    await record("overview-collapsed");
    await expand.click();
    await page.getByRole("button", { name: "折叠侧栏" }).waitFor();
    const nav = page.getByRole("button", { name: "项目概览" }).or(page.getByRole("link", { name: "项目概览" })).first();
    probe.checks.sidebar_expands_and_nav_operable = (await foldMetrics(page, nav, viewport)).hittable === true;
    const add = page.getByRole("button", { name: "添加一集" });
    probe.checks.primary_action_operable = (await foldMetrics(page, add, viewport)).hittable === true;
    await add.click();
    probe.checks.primary_action_opens_menu = await page
      .getByRole("menuitem", { name: "新建一集" })
      .waitFor({ timeout: 5_000 })
      .then(() => true, () => false);
    await page.keyboard.press("Escape");
    probe.checks.overview_no_overflow_x = (await page.evaluate(inspectLayout)).documentScrollWidth <= viewport.width;
    await record("overview-expanded");
  } catch (error) {
    probe.checks.drive_completed = false;
    finding(cell, "drive_failed", String(error).slice(0, 400));
  }
  for (const [name, ok] of Object.entries(probe.checks)) if (!ok) finding(cell, `narrow_${name}`, false);
  for (const e of errors) finding(cell, "network_or_console", e);
  probe.errors = errors;
  report.narrow.push(probe);
  await context.close();
}

function summarize() {
  const lines = [
    `# verify-arcreel 报告 ${runId}`,
    "",
    `- 实例：${BASE}；数据根：${dataDir}`,
    `- 种子项目：${report.seed?.project ?? "-"}（${report.seed?.title ?? "-"}）；引导跳过：${report.seed?.onboarding_skipped}`,
    `- 持久化回读：${JSON.stringify(report.seed?.persisted ?? {})}`,
    `- 主题设置持久化：${report.theme_persistence.map((t) => `${t.theme}=${t.ok ? "通过" : "失败"}`).join("，")}`,
    `- 发现项总数：${report.findings.length}`,
    "",
    "| 主题 | 视口 | 页面 | 主画面首屏 | 主 CTA 首屏可点 | 横向溢出 | 裁切 | 越界横滚 | 黑话/原始数据 | 文本对比度失败/检查数 | 最低比 | 控件边界失败/检查数 |",
    "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
  ];
  const rows = [
    ...(report.seed_overlays ?? []).map((s) => ({ theme: "light", viewport: "1440x900（种子）", s })),
    ...report.cells.flatMap((cell) =>
      cell.screens.map((s) => ({ theme: cell.theme, viewport: `${cell.viewport}${cell.spot_check ? "（4K 抽检）" : ""}`, s })),
    ),
  ];
  for (const { theme, viewport, s } of rows) {
    lines.push(
      `| ${theme} | ${viewport} | ${s.screen} | ${s.main_above_fold ? "✓" : "✗"} | ${s.cta_above_fold && s.cta_hittable ? "✓" : "✗"} | ${s.doc_overflow_x ? "✗" : "✓"} | ${s.clipped} | ${s.stray_scroll_x} | ${s.leaks} | ${s.text_contrast_fail}/${s.text_checked} | ${s.min_text_ratio === Infinity ? "-" : s.min_text_ratio} | ${s.control_contrast_fail}/${s.controls_checked} |`,
    );
  }
  lines.push("", "## 窄窗探针（1024×768，仅判可操作性）", "");
  for (const n of report.narrow) lines.push(`- ${n.theme}：${Object.entries(n.checks).map(([k, v]) => `${k}=${v ? "✓" : "✗"}`).join("，")}`);
  const byKind = {};
  for (const f of report.findings) byKind[f.kind] = (byKind[f.kind] ?? 0) + 1;
  lines.push("", "## 发现项分类", "", ...Object.entries(byKind).map(([k, v]) => `- ${k}: ${v}`), "", "明细见 report.json 的 findings 与各页面同名 .json。");
  writeFileSync(join(evidenceDir, "summary.md"), `${lines.join("\n")}\n`);
}

try {
  const project = args.project ?? (await seed());
  if (args.project) report.seed = { project, title: null, onboarding_skipped: null, persisted: {}, steps: [], errors: [] };
  const themes = args.themes.split(",").filter(Boolean);
  for (const theme of themes) await themePersistence(theme);
  for (const theme of themes) for (const vp of args.viewports.split(",").filter(Boolean)) await runCell(project, theme, vp);
  if (!args["no-narrow"]) for (const theme of themes) await runNarrow(project, theme);
} catch (error) {
  finding("run", "drive_failed", String(error).slice(0, 600));
} finally {
  await browser.close();
  writeFileSync(join(evidenceDir, "report.json"), JSON.stringify(report, null, 2));
  summarize();
  console.log(JSON.stringify({ evidence_dir: evidenceDir, findings: report.findings.length, summary: join(evidenceDir, "summary.md") }));
  process.exitCode = report.findings.length ? 1 : 0;
}
