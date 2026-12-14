#!/usr/bin/env node
import { execFileSync, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, isAbsolute, join, relative, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { measureContrast, operability, probeFocus, RESTING_MIN, scanTextLeaks } from "./probes.mjs";
import { EXIT, verdict } from "./verdict.mjs";

const SCRIPTS = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(SCRIPTS, "../../../..");
const { chromium, expect } = createRequire(join(ROOT, "frontend/package.json"))("@playwright/test");
const { inspectLayout } = await import(pathToFileURL(join(ROOT, "frontend/e2e/support/layout-probe.ts")).href);

const DESKTOP = ["1180x800", "1280x800", "1440x900", "1920x1080", "2560x1440"];
const SPOT_4K = "3840x2160";
const NARROW = "1024x768";
const THEMES = ["light", "dark"];
const EPISODE = { body: "雨停了。她推开门，看见他站在路灯下。" };
const MAX_FOCUS_PROBES = 10;
const usage = (message) => {
  console.error(`${message}\n用法：node drive.mjs --data-dir <DATA_DIR> [--evidence-dir <DIR>] [--themes light,dark] [--viewports 1280x800,...] [--no-narrow] [--project <name>] [--password <P>]`);
  process.exit(EXIT.INVALID);
};
const attempt = (what, fn) => {
  try {
    return fn();
  } catch (error) {
    return usage(`${what}：${error.message}`);
  }
};

const { values: args } = attempt("参数无法解析", () => parseArgs({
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
}));
if (!args["data-dir"]) usage("缺少 --data-dir");
const themes = [...new Set(args.themes.split(",").map((s) => s.trim()).filter(Boolean))];
const viewports = [...new Set(args.viewports.split(",").map((s) => s.trim()).filter(Boolean))];
if (themes.length === 0 || themes.some((t) => !THEMES.includes(t))) usage(`--themes 须为 ${THEMES.join("/")} 的非空子集，得到「${args.themes}」`);
const validViewport = (v) => {
  if (!/^\d{3,4}x\d{3,4}$/.test(v)) return false;
  const [w, h] = v.split("x").map(Number);
  return w >= 320 && h >= 200;
};
if (viewports.length === 0 || viewports.some((v) => !validViewport(v))) usage(`--viewports 须为非空的有效 <宽>x<高>（至少 320x200）列表，得到「${args.viewports}」`);
const maxTargets = Number(args["max-contrast-targets"]);
if (!Number.isInteger(maxTargets) || maxTargets <= 0) usage("--max-contrast-targets 须为正整数");

const dataDir = attempt("数据根不存在", () => realpathSync(resolve(args["data-dir"])));
const readJson = (name) =>
  attempt(`${name} 缺失或无效（实例已 stop，或不是 verify-arcreel launch 启动的）`, () => JSON.parse(readFileSync(join(dataDir, name), "utf-8")));
const state = readJson("instance.json");
const sidecar = readJson("verify-arcreel.json");
const BASE = state.base_url;
const runId = new Date().toISOString().replace(/[:.]/g, "-");
const evidenceRoot = resolve(args["evidence-dir"] ?? join(tmpdir(), "verify-arcreel-evidence"));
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
if (within(dataDir, evidenceRoot) || (within(ROOT, evidenceRoot) && !gitIgnored(evidenceRoot))) {
  usage(`证据目录须位于数据根之外，且不能是仓库内会被 git 跟踪的路径：${evidenceRoot}`);
}
const evidenceDir = join(evidenceRoot, `run-${runId}-${String(sidecar.build_commit).slice(0, 12)}`);
attempt("无法创建本次运行的证据目录", () => {
  mkdirSync(evidenceRoot, { recursive: true });
  mkdirSync(evidenceDir);
});

const runNarrowProbe = !args["no-narrow"];
const requested = [
  ...(args.project ? [] : ["seed"]),
  ...themes.map((t) => `theme/${t}`),
  ...themes.flatMap((t) => viewports.map((v) => `${t}/${v}`)),
  ...(runNarrowProbe ? themes.map((t) => `${t}/${NARROW}-narrow`) : []),
];
const completed = [];
const report = {
  run_id: runId,
  target_commit: sidecar.build_commit,
  repo_head_at_drive: execFileSync("git", ["rev-parse", "HEAD"], { cwd: ROOT, encoding: "utf-8" }).trim(),
  base_url: BASE,
  data_dir: dataDir,
  evidence_dir: evidenceDir,
  matrix: { themes, viewports, narrow: runNarrowProbe, full: themes.length === 2 && [...DESKTOP, SPOT_4K].every((v) => viewports.includes(v)) && runNarrowProbe && !args.project },
  doctor: [],
  seed: null,
  theme_persistence: [],
  cells: [],
  narrow: [],
  disabled_ctas: [],
  findings: [],
};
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

function doctorCheck(reason) {
  const run = spawnSync("uv", ["run", "python", join(SCRIPTS, "instance.py"), "doctor", "--data-dir", dataDir, "--password", args.password], {
    cwd: ROOT,
    encoding: "utf-8",
  });
  let result = null;
  try {
    result = JSON.parse(run.stdout);
  } catch {}
  const ok = run.status === 0 && result?.ok === true;
  report.doctor.push({ reason, ok, exit_code: run.status, failed: result?.checks?.filter((c) => !c.ok) ?? [], stderr: run.stderr?.trim().slice(-400) || undefined });
  return ok;
}

let browser = null;

async function newPage(viewport, theme, where, { presetTheme = true } = {}) {
  const context = await browser.newContext({
    viewport,
    deviceScaleFactor: 1,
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

const createButton = (page) => page.getByRole("button", { name: "新建项目" });
const episodeShot = (page) => page.locator("article").getByText(EPISODE.body, { exact: true }).first();
const projectCards = (page) => page.getByRole("list", { name: "项目" }).getByRole("listitem");
const projectsOnDisk = () => {
  const dir = join(dataDir, "data", "projects");
  return existsSync(dir) ? readdirSync(dir, { withFileTypes: true }).filter((d) => d.isDirectory() && !d.name.startsWith(".")).length : 0;
};

const ONBOARDING = {
  name: "onboarding",
  main: (page) => page.getByRole("dialog", { name: /欢迎使用/ }),
  cta: (page) => page.getByRole("dialog", { name: /欢迎使用/ }).getByRole("button", { name: "下一步" }),
  focusProbe: false,
};

async function openLobbySkippingOnboarding(page) {
  const status = onboardingSeen(page);
  await page.goto(`${BASE}/`);
  const seen = await status;
  if (seen === false) {
    const popover = page.getByRole("dialog", { name: /欢迎使用/ });
    await ONBOARDING.cta(page).waitFor();
    report.seed_overlays = [await capture(page, "seed", ONBOARDING, size("1440x900"), "seed")];
    const marked = page.waitForResponse((r) => r.url().endsWith("/onboarding/seen"));
    await popover.getByRole("button", { name: "跳过" }).click();
    expect((await marked).ok()).toBe(true);
    await popover.waitFor({ state: "hidden" });
    return true;
  }
  return false;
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
  const checks = {};
  const skipped = await openLobbySkippingOnboarding(page);
  await step(skipped ? "lobby-after-onboarding-skip" : "lobby");

  await createButton(page).click();
  const wizard = page.getByRole("dialog", { name: "新建项目" });
  const titleBox = wizard.getByRole("textbox", { name: "项目标题" });
  checks.wizard_initial_focus = await expect(titleBox).toBeFocused({ timeout: 5_000 }).then(() => true, () => false);
  const title = `验收项目 ${runId.slice(5, 16)}`;
  await titleBox.fill(title);
  for (const name of [/空白项目/, /旁白\/解说/, /分镜图生视频/]) {
    const radio = wizard.getByRole("radio", { name });
    await radio.locator("xpath=ancestor::label[1]").click();
    await expect(radio).toBeChecked();
  }
  const create = wizard.getByRole("button", { name: "创建空白项目" });
  await expect(create).toBeEnabled();
  await step("new-project");
  await create.click();
  await page.waitForURL(/\/app\/studio\/[^/]+\/episodes\/1\/script$/);
  const project = new URL(page.url()).pathname.split("/")[3];
  await expect(page.getByRole("heading", { name: title, exact: true })).toBeVisible();
  await step("first-episode");
  const sourceTab = page.getByRole("button", { name: "本集原文", exact: true });
  await sourceTab.click();
  const source = page.getByRole("textbox", { name: /在本集原文中选中/ });
  await source.fill(EPISODE.body);
  await step("source-draft");
  const saved = page.waitForResponse((r) => r.request().method() === "PUT" && r.url().endsWith("/episodes/1/source"));
  await page.getByRole("button", { name: /^保存/ }).click();
  expect((await saved).ok()).toBe(true);
  await page.getByRole("button", { name: "正文", exact: true }).click();
  await page.getByRole("button", { name: "手动添加第一镜" }).click();
  await page.getByRole("textbox", { name: "旁白原文" }).fill(EPISODE.body);
  await page.getByRole("spinbutton").first().fill("3");
  await page.getByRole("textbox", { name: "分镜图提示词" }).fill("雨后的街道，一盏路灯");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  const shotText = episodeShot(page);
  await shotText.waitFor();
  await step("shot-saved");
  await page.reload();
  const shows = (locator) => locator.waitFor({ timeout: 15_000 }).then(() => true, () => false);
  const persisted = {
    project_title: await shows(page.getByRole("heading", { name: title, exact: true })),
    episode_shot: await shows(shotText),
  };
  await sourceTab.click();
  persisted.episode_body = await expect(source).toHaveValue(EPISODE.body).then(() => true, () => false);
  await step("source-reloaded");
  await page.goto(BASE);
  persisted.lobby_card = await shows(projectCards(page).filter({ hasText: title }));
  await step("lobby-after-reload");
  const projectDir = join(dataDir, "data", "projects", project);
  const projectJson = join(projectDir, "project.json");
  persisted.disk_project_title = existsSync(projectJson) && readFileSync(projectJson, "utf-8").includes(title);
  const episodeFile = join(projectDir, "source", "episode_1.txt");
  persisted.disk_episode_source = existsSync(episodeFile) && readFileSync(episodeFile, "utf-8").trim() === EPISODE.body;
  for (const [key, ok] of Object.entries(persisted)) if (!ok) finding("seed", "persistence", `${key} 未回读到`);
  for (const [key, ok] of Object.entries(checks)) if (!ok) finding("seed", key, false);

  for (const e of errors) finding("seed", "network_or_console", e);
  report.seed = { project, title, onboarding_skipped: skipped, persisted, checks, steps, errors };
  await context.close();
  return project;
}

async function themePersistence(theme) {
  const { context, page, errors } = await newPage(size("1440x900"), theme === "dark" ? "light" : "dark", `theme-${theme}`, { presetTheme: false });
  await page.goto(`${BASE}/app/settings?section=appearance`);
  const label = theme === "dark" ? "深色" : "浅色";
  const choice = page.getByRole("radiogroup", { name: "主题" }).getByRole("radio", { name: new RegExp(`^${label}`) });
  await choice.click();
  const applied = await page.evaluate(() => document.documentElement.classList.contains("dark"));
  await page.reload();
  await choice.waitFor();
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
  const wizardCount = {};
  return [
    {
      name: "lobby",
      open: (page) => page.goto(`${BASE}/`),
      main: (page) => page.getByRole("list", { name: "项目" }),
      cta: createButton,
    },
    {
      name: "create-wizard",
      open: async (page) => {
        await projectCards(page).first().waitFor();
        wizardCount.cards = await projectCards(page).count();
        wizardCount.disk = projectsOnDisk();
        await createButton(page).click();
        await page.getByRole("dialog", { name: "新建项目" }).getByRole("textbox", { name: "项目标题" }).waitFor();
      },
      main: (page) => page.getByRole("dialog", { name: "新建项目" }),
      cta: (page) => page.getByRole("dialog", { name: "新建项目" }).getByRole("button", { name: /创建并导入小说/ }),
      close: async (page, where) => {
        await page.getByRole("dialog", { name: "新建项目" }).getByRole("button", { name: "取消" }).click();
        await page.getByRole("dialog", { name: "新建项目" }).waitFor({ state: "hidden" });
        const after = { cards: await projectCards(page).count(), disk: projectsOnDisk(), url: new URL(page.url()).pathname };
        if (after.cards !== wizardCount.cards || after.disk !== wizardCount.disk || after.url !== "/app/studio") {
          finding(where, "wizard_cancel_changed_projects", { before: { ...wizardCount }, after });
        }
      },
    },
    ...[
      ["script", "脚本", "本集原文"],
      ["assets", "资产", "补本集设定图"],
      ["shots", "分镜", "全集"],
      ["edit", "剪辑", "按脚本建立剪辑时间线"],
    ].map(([name, stage, action]) => ({
      name,
      open: async (page) => {
        if (name === "script") await page.locator(`a[href="/app/studio/${project}"]`).click();
        else await page.getByRole("button", { name: stage, exact: true }).click();
        await expect(page.locator(`[data-stage="${name}"]`)).toHaveAttribute("aria-current", "page");
        if (name === "script") await episodeShot(page).waitFor();
        if (name === "shots") {
          await page.getByRole("button", { name: "E1S01", exact: true }).click();
          const inspector = page.getByTestId("studio-inspector");
          await inspector.getByRole("combobox", { name: "视频模型" }).waitFor();
          await inspector.getByText("需要视频模型", { exact: true }).waitFor();
        }
      },
      main: (page) => page.getByTestId("studio-stage"),
      cta: (page) => page.getByRole("button", { name: action, exact: true }),
      sidebar: name === "script",
    })),
  ];
}

async function capture(page, cell, screen, viewport, prefix) {
  if (screen.focusProbe !== false) {
    await page.evaluate(() => document.activeElement instanceof HTMLElement && document.activeElement.blur());
  }
  await settle(page);
  const file = shot(`${prefix}/${screen.name}.png`);
  const png = await page.screenshot({ path: file });
  const layout = await page.evaluate(inspectLayout);
  const main = await operability(screen.main(page), viewport, { role: "main" });
  const cta = await operability(screen.cta(page), viewport, { role: "cta" });
  const leaks = await page.evaluate(scanTextLeaks);
  const contrast = await page.evaluate(measureContrast, { png: png.toString("base64"), maxTargets, restingMin: RESTING_MIN });
  const where = `${cell}/${screen.name}`;

  const focus = [];
  if (screen.focusProbe !== false) {
    for (const control of contrast.controls.slice(0, MAX_FOCUS_PROBES)) {
      const result = await probeFocus(page, `[data-verify-probe="${control.probe}"]`, `[data-verify-frame="${control.probe}"]`);
      control.focus = result;
      focus.push({ el: control.el, ...result });
    }
    if (cta.visible && !cta.disabled) {
      await screen.cta(page).evaluate((el) => el.setAttribute("data-verify-cta", ""));
      const result = await probeFocus(page, "[data-verify-cta]");
      await screen.cta(page).evaluate((el) => el.removeAttribute("data-verify-cta"));
      cta.focus = result;
      focus.push({ el: "cta", ...result });
    }
  }

  const textFails = contrast.text.filter((t) => (t.passes !== undefined ? !t.passes : t.ratio < t.required));
  const restingFails = contrast.controls.filter((c) => !c.resting.ok);
  const focusFails = focus.filter((f) => f.focusable && !f.visible);
  const docOverflowX = layout.documentScrollWidth > layout.viewportWidth;
  const metrics = {
    screen: screen.name,
    screenshot: relative(evidenceDir, file),
    main_above_fold: main.visible && main.inside,
    main_hittable: Boolean(main.hittable),
    cta_above_fold: cta.visible && cta.inside,
    cta_state: !cta.visible ? "missing" : cta.disabled ? "disabled" : "enabled",
    cta_operable: Boolean(cta.operable),
    cta_ok: cta.disabled ? Boolean(cta.unobscured) : Boolean(cta.operable),
    doc_overflow_x: docOverflowX,
    clipped: layout.clipped.length,
    stray_scroll_x: layout.strayScrollX.length,
    leaks: leaks.length,
    text_checked: contrast.text.length,
    text_contrast_fail: textFails.length,
    min_text_ratio: contrast.text.reduce((m, t) => Math.min(m, t.ratio), Infinity),
    controls_checked: contrast.controls.length,
    control_resting_fail: restingFails.length,
    focus_probed: screen.focusProbe === false ? null : focus.length,
    focus_fail: focusFails.length,
    main,
    cta,
  };
  if (!metrics.main_above_fold) finding(where, "main_below_fold", main);
  else if (!metrics.main_hittable) finding(where, "main_obscured", main);
  if (!metrics.cta_above_fold || !metrics.cta_ok) finding(where, "cta_not_operable_above_fold", cta);
  else if (cta.disabled) report.disabled_ctas.push({ where, box: cta.box, unobscured: cta.unobscured });
  if (screen.name === "create-wizard") {
    const dialog = page.getByRole("dialog", { name: "新建项目" });
    const hintVisible = await dialog.getByText(/还需要：/).isVisible();
    if (!cta.disabled || !hintVisible) {
      finding(where, "wizard_required_gate", { next_disabled: cta.disabled, hint_visible: hintVisible });
    }
  }
  if (docOverflowX) finding(where, "doc_overflow_x", { scrollWidth: layout.documentScrollWidth, viewport: layout.viewportWidth });
  for (const c of layout.clipped) finding(where, "clipped", c);
  for (const s of layout.strayScrollX) finding(where, "stray_scroll_x", s);
  for (const l of leaks) finding(where, "ui_leak", l);
  for (const t of textFails) finding(where, "text_contrast", t);
  for (const c of restingFails) finding(where, "control_resting_affordance", { el: c.el, frame: c.frame, ...c.resting });
  for (const f of focusFails) finding(where, f.measured === false ? "focus_unmeasured" : "focus_indicator", f);
  if (screen.sidebar && viewport.width >= 1280) {
    const collapsed = await page.getByRole("button", { name: "展开侧栏" }).isVisible();
    metrics.sidebar = collapsed ? "collapsed" : "expanded";
    if (collapsed) finding(where, "sidebar_collapsed_on_desktop", viewport);
  }
  writeFileSync(shot(`${prefix}/${screen.name}.json`), JSON.stringify({ metrics, layout, leaks, contrast, focus }, null, 2));
  return metrics;
}

async function runCell(project, theme, vpName) {
  const viewport = size(vpName);
  const cell = `${theme}/${vpName}`;
  const all = screens(project);
  const errors = [];
  const result = { theme, viewport: vpName, spot_check: vpName === SPOT_4K, screens: [], expected_screens: all.length, errors };
  let context = null;
  let page = null;
  try {
    const created = await newPage(viewport, theme, cell);
    context = created.context;
    page = created.page;
    result.errors = created.errors;
    const status = onboardingSeen(page);
    for (const screen of all) {
      await screen.open(page);
      if (screen.name === "lobby" && (await status) !== true) finding(cell, "onboarding_not_seen", { seen: await status });
      await screen.main(page).waitFor();
      await screen.cta(page).waitFor();
      const dark = await page.evaluate(() => document.documentElement.classList.contains("dark"));
      if (dark !== (theme === "dark")) finding(`${cell}/${screen.name}`, "theme_not_applied", { dark });
      result.screens.push(await capture(page, cell, screen, viewport, cell));
      if (screen.close) await screen.close(page, `${cell}/${screen.name}`);
    }
  } catch (error) {
    finding(cell, "drive_failed", String(error).slice(0, 400));
    if (page) await page.screenshot({ path: shot(`${cell}/drive-failure.png`) }).catch(() => {});
  } finally {
    for (const e of result.errors) finding(cell, "network_or_console", e);
    report.cells.push(result);
    if (context) await context.close();
  }
  return result.screens.length === all.length;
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
  let completedProbe = false;
  try {
    await page.goto(`${BASE}/`);
    const create = createButton(page);
    await create.waitFor();
    probe.checks.lobby_cta_operable = (await operability(create, viewport, { role: "cta" })).operable === true;
    probe.checks.lobby_no_overflow_x = (await page.evaluate(inspectLayout)).documentScrollWidth <= viewport.width;
    await record("lobby");

    await page.locator(`a[href="/app/studio/${project}"]`).click();
    const shell = page.getByTestId("studio-shell");
    await expect(shell).toHaveAttribute("data-layout-mode", "drawers");
    await page.getByRole("button", { name: "分镜", exact: true }).click();
    const nav = page.getByRole("button", { name: "展开侧栏" });
    const collapse = page.getByRole("button", { name: "收起侧栏" });
    if (await collapse.isVisible()) await collapse.click();
    await expect(shell).toHaveAttribute("data-sidebar", "rail");
    await record("rail");
    await nav.click();
    await collapse.waitFor();
    probe.checks.sidebar_expands_and_nav_operable = (await operability(collapse, viewport, { role: "cta" })).operable === true;
    const open = page.getByRole("button", { name: "打开检查器" });
    probe.checks.primary_action_operable = (await operability(open, viewport, { role: "cta" })).operable === true;
    await open.click();
    await expect(page.getByTestId("studio-inspector")).toBeVisible();
    await record("inspector");
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("studio-inspector")).toBeHidden();
    await page.getByRole("button", { name: "新会话", exact: true }).click();
    await expect(page.getByTestId("studio-agent")).toBeVisible();
    await record("agent");
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("studio-agent")).toBeHidden();
    probe.checks.drawers_open_and_close = true;
    probe.checks.workbench_no_overflow_x = (await page.evaluate(inspectLayout)).documentScrollWidth <= viewport.width;
    completedProbe = true;
  } catch (error) {
    probe.checks.drive_completed = false;
    finding(cell, "drive_failed", String(error).slice(0, 400));
  }
  for (const [name, ok] of Object.entries(probe.checks)) if (!ok && name !== "drive_completed") finding(cell, `narrow_${name}`, false);
  for (const e of errors) finding(cell, "network_or_console", e);
  probe.errors = errors;
  report.narrow.push(probe);
  await context.close();
  return completedProbe;
}

function summarize(result) {
  const lines = [
    `# verify-arcreel 报告 ${runId}`,
    "",
    `- 结论：**${result.status}**（退出码 ${result.exit_code}）；阻断 ${result.blocking_count}，基线 ${result.baseline_count}；覆盖 ${result.coverage.completed}/${result.coverage.requested}${result.coverage.missing.length ? `，缺 ${result.coverage.missing.join("、")}` : ""}`,
    `- 目标 commit：${report.target_commit}；驱动时 HEAD：${report.repo_head_at_drive}；全量矩阵：${report.matrix.full ? "是" : "否"}`,
    `- 实例：${BASE}；数据根：${dataDir}`,
    `- 种子项目：${report.seed?.project ?? "-"}（${report.seed?.title ?? "-"}）；引导跳过：${report.seed?.onboarding_skipped}；向导初始焦点：${report.seed?.checks?.wizard_initial_focus ?? "-"}`,
    `- 持久化回读：${JSON.stringify(report.seed?.persisted ?? {})}`,
    `- 主题设置持久化：${report.theme_persistence.map((t) => `${t.theme}=${t.ok ? "通过" : "失败"}`).join("，")}`,
    `- 禁用态 CTA（可见且未遮挡，单列不判失败）：${report.disabled_ctas.length}`,
    "",
    "| 主题 | 视口 | 页面 | 主画面首屏/可命中 | 主 CTA（状态） | 横向溢出 | 裁切 | 越界横滚 | 黑话/原始数据 | 文本对比度失败/检查数 | 最低比 | 控件常态无线索/检查数 | 焦点不可见/探测数 |",
    "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
  ];
  const rows = [
    ...(report.seed_overlays ?? []).map((s) => ({ theme: "light", viewport: "1440x900（种子）", s })),
    ...report.cells.flatMap((cell) =>
      cell.screens.map((s) => ({ theme: cell.theme, viewport: `${cell.viewport}${cell.spot_check ? "（4K 抽检）" : ""}`, s })),
    ),
  ];
  const mark = (ok) => (ok ? "✓" : "✗");
  for (const { theme, viewport, s } of rows) {
    lines.push(
      `| ${theme} | ${viewport} | ${s.screen} | ${mark(s.main_above_fold)}/${mark(s.main_hittable)} | ${mark(s.cta_above_fold && s.cta_ok)}（${s.cta_state}） | ${s.doc_overflow_x ? "✗" : "✓"} | ${s.clipped} | ${s.stray_scroll_x} | ${s.leaks} | ${s.text_contrast_fail}/${s.text_checked} | ${s.min_text_ratio === Infinity ? "-" : s.min_text_ratio} | ${s.control_resting_fail}/${s.controls_checked} | ${s.focus_probed === null ? "-" : `${s.focus_fail}/${s.focus_probed}`} |`,
    );
  }
  lines.push("", "## 窄窗探针（1024×768，仅判可操作性）", "");
  for (const n of report.narrow) lines.push(`- ${n.theme}：${Object.entries(n.checks).map(([k, v]) => `${k}=${v ? "✓" : "✗"}`).join("，")}`);
  const group = (list) => {
    const byKind = {};
    for (const f of list) {
      const key = f.baseline_id ? `${f.baseline_id} ${f.kind}` : f.kind;
      byKind[key] = (byKind[key] ?? 0) + 1;
    }
    return Object.entries(byKind).map(([k, v]) => `- ${k}: ${v}`);
  };
  lines.push("", "## 阻断发现项", "", ...(result.blocking.length ? group(result.blocking) : ["- 无"]));
  lines.push("", "## 已知基线观察", "", ...(result.baseline.length ? group(result.baseline) : ["- 无"]));
  lines.push("", "## Doctor", "", ...report.doctor.map((d) => `- ${d.reason}：${d.ok ? "通过" : `失败 ${JSON.stringify(d.failed.map((c) => c.name))}`}`));
  lines.push("", "明细见 report.json 的 blocking / baseline 与各页面同名 .json。");
  writeFileSync(join(evidenceDir, "summary.md"), `${lines.join("\n")}\n`);
}

let aborted = false;
const recheck = (where) => {
  if (doctorCheck(`${where} 失败后复检`)) return true;
  finding(where, "instance_unhealthy", report.doctor.at(-1).failed);
  aborted = true;
  return false;
};
try {
  if (!doctorCheck("开跑前门禁")) {
    finding("run", "instance_unhealthy", report.doctor.at(-1).failed);
    aborted = true;
  } else {
    browser = await chromium.launch();
    const project = args.project ?? (await seed().catch((error) => {
      finding("seed", "drive_failed", String(error).slice(0, 600));
      return null;
    }));
    if (project && !args.project) completed.push("seed");
    if (args.project) report.seed = { project, title: null, onboarding_skipped: null, persisted: {}, checks: {}, steps: [], errors: [] };
    if (!project) recheck("seed");
    for (const theme of themes) {
      if (aborted || !project) break;
      try {
        await themePersistence(theme);
        completed.push(`theme/${theme}`);
      } catch (error) {
        finding(`theme-${theme}`, "drive_failed", String(error).slice(0, 400));
        if (!recheck(`theme-${theme}`)) break;
      }
    }
    for (const theme of themes) {
      for (const vp of viewports) {
        if (aborted || !project) break;
        if (await runCell(project, theme, vp)) completed.push(`${theme}/${vp}`);
        else recheck(`${theme}/${vp}`);
      }
    }
    if (runNarrowProbe) {
      for (const theme of themes) {
        if (aborted || !project) break;
        if (await runNarrow(project, theme)) completed.push(`${theme}/${NARROW}-narrow`);
        else recheck(`${theme}/${NARROW}-narrow`);
      }
    }
  }
} catch (error) {
  finding("run", "drive_failed", String(error).slice(0, 600));
} finally {
  await browser?.close();
  const result = verdict({ findings: report.findings, requested, completed, aborted });
  const { blocking, baseline, ...headline } = result;
  Object.assign(report, headline, { requested_units: requested, completed_units: completed, blocking, baseline });
  delete report.findings;
  writeFileSync(join(evidenceDir, "report.json"), JSON.stringify(report, null, 2));
  summarize(result);
  console.log(
    JSON.stringify({
      status: result.status,
      exit_code: result.exit_code,
      blocking_count: result.blocking_count,
      baseline_count: result.baseline_count,
      coverage_complete: result.coverage_complete,
      evidence_dir: evidenceDir,
      summary: join(evidenceDir, "summary.md"),
    }),
  );
  process.exitCode = result.exit_code;
}
