#!/usr/bin/env node
// Run against a disposable local_instance. Pass --project to use an existing project with episode 1.
import { parseArgs } from "node:util";
import { chromium } from "@playwright/test";

const { values } = parseArgs({ options: {
  "base-url": { type: "string" },
  scenario: { type: "string", default: "shell" },
  project: { type: "string" },
} });

async function fixture(request) {
  if (values.project) return encodeURIComponent(values.project);
  const name = "studio-shell-probe";
  const path = "/api/v1/projects";
  const projects = await request.get(path);
  if (!projects.ok()) throw new Error(await projects.text());
  const post = async (url, data) => {
    const response = await request.post(url, { data });
    if (!response.ok()) throw new Error(await response.text());
  };
  const exists = (await projects.json()).projects.some((p) => p.name === name);
  if (!exists) {
    await post(path, { name, title: "Studio Glass", generation_mode: "storyboard" });
  }
  const detail = await request.get(`${path}/${name}`);
  if (!detail.ok()) throw new Error(await detail.text());
  const episodes = (await detail.json()).episodes ?? [];
  if (!episodes.some((ep) => ep.episode === 1)) {
    await post(`${path}/${name}/episodes`, { title: "First light", source_text: "Rain falls over the city." });
  }
  return name;
}

async function measure(page, drive) {
  await page.evaluate(() => new Promise((ready) => {
    const deltas = [], tasks = [];
    const observer = new PerformanceObserver((list) => tasks.push(...list.getEntries()));
    observer.observe({ type: "longtask" });
    let last, frame;
    function tick(now) {
      if (last !== undefined) deltas.push(now - last);
      else ready();
      last = now;
      frame = requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
    window.finishProbe = () => {
      cancelAnimationFrame(frame);
      tasks.push(...observer.takeRecords());
      observer.disconnect();
      deltas.sort((a, b) => a - b);
      const percentile = (p) => Number(deltas[Math.ceil(p * deltas.length) - 1].toFixed(2));
      return {
        frames: deltas.length,
        frameMs: { p50: percentile(.5), p95: percentile(.95), max: percentile(1) },
        longTasks: { count: tasks.length, maxMs: Math.max(0, ...tasks.map((t) => t.duration)) },
      };
    };
  }));
  await drive();
  await settle(page);
  return page.evaluate(() => window.finishProbe());
}

// Include the interaction transition and the final paint, without sampling page startup.
function settle(page) {
  return page.evaluate(() => new Promise((resolve) => {
    let remaining = 12;
    function next() {
      if (--remaining) requestAnimationFrame(next);
      else resolve();
    }
    requestAnimationFrame(next);
  }));
}

const desktop = { width: 1440, height: 900 };
async function shell(page) {
  const project = await fixture(page.request);
  await page.goto(`/app/studio/${project}/episodes/1/script`);
  const inspector = page.getByTestId("studio-inspector");
  await inspector.waitFor();
  await page.getByTestId("studio-episode-list").locator("[aria-current]").waitFor();
  await settle(page);
  const resize = await measure(page, async () => {
    await page.setViewportSize({ width: 1180, height: 800 });
    await settle(page);
    await page.setViewportSize(desktop);
  });
  const toggle = page.getByTestId("studio-sidebar").getByRole("button", { name: /收起侧栏|展开侧栏|(?:Collapse|Expand) sidebar/i });
  const sidebar = await measure(page, async () => {
    await toggle.click();
    await settle(page);
    await toggle.click();
  });
  const handle = page.locator('[role="separator"][data-resize="inspector"]');
  const box = await handle.count() ? await handle.boundingBox() : null;
  let drag = null;
  if (box) {
    const x = box.x + box.width / 2, y = box.y + box.height / 2;
    const before = await inspector.boundingBox();
    await page.mouse.move(x, y);
    drag = await measure(page, async () => {
      await page.mouse.down();
      await page.mouse.move(x - 80, y, { steps: 20 });
      await page.mouse.up();
    });
    if ((await inspector.boundingBox()).width <= before.width) throw new Error("Inspector did not resize");
  }
  return { resize, sidebar, drag };
}

const scenarios = new Map([["shell", shell]]);
const run = scenarios.get(values.scenario);
const baseURL = values["base-url"];
if (!run || !baseURL) throw new Error("Usage: runtime-probe.mjs --base-url <url> --scenario shell [--project <name>]");
if (!values.project && !["localhost", "127.0.0.1", "[::1]"].includes(new URL(baseURL).hostname)) {
  throw new Error("Automatic fixture creation requires a local instance");
}
const browser = await chromium.launch();
try {
  const page = await browser.newPage({ baseURL, viewport: desktop, locale: "zh-CN" });
  console.log(JSON.stringify({ scenario: values.scenario, ...await run(page) }, null, 2));
} finally {
  await browser.close();
}
