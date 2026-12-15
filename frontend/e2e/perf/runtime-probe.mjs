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
  const name = `studio-${values.scenario}-probe`;
  const path = "/api/v1/projects";
  const projects = await request.get(path);
  if (!projects.ok()) throw new Error(await projects.text());
  const post = async (url, data) => {
    const response = await request.post(url, { data });
    if (!response.ok()) throw new Error(await response.text());
  };
  const exists = (await projects.json()).projects.some((p) => p.name === name);
  if (!exists) {
    await post(path, { name, title: "Studio Glass", content_mode: "narration", generation_mode: "storyboard" });
  }
  const detail = await request.get(`${path}/${name}`);
  if (!detail.ok()) throw new Error(await detail.text());
  const episodes = (await detail.json()).project.episodes;
  if (!episodes.some((ep) => ep.episode === 1)) {
    await post(`${path}/${name}/episodes`, { title: "First light", source_text: "Rain falls over the city." });
  }
  if (values.scenario === "filmstrip" || values.scenario === "manuscript") {
    const base = `${path}/${name}`;
    await post("/api/v1/onboarding/seen", {});
    if (!episodes.find((ep) => ep.episode === 1 && ep.script_status === "generated")) await post(`${base}/episodes/1/blank-script`);
    const snapshot = await request.get(`${base}/scripts/episode_1.json`);
    if (!snapshot.ok()) throw new Error(await snapshot.text());
    const { script, revision } = await snapshot.json();
    const segments = script.segments;
    if (segments.length < 32) {
      const operations = [];
      let after_id = segments.at(-1)?.segment_id ?? null;
      for (let i = segments.length + 1; i <= 32; i++) {
        const segment_id = `E1S${String(i).padStart(2, "0")}`;
        operations.push({ op: "insert_after", after_id, item: {
          segment_id, novel_text: `Rain over the city · ${i}`, duration_seconds: 4, segment_break: false,
          characters_in_segment: [], scenes: [], props: [], image_prompt: "Rain", video_prompt: "Push in",
        } });
        after_id = segment_id;
      }
      await post(`${base}/script-edits`, { episode: 1, expected_revision: revision, operations });
    }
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

async function filmstrip(page) {
  const project = await fixture(page.request);
  await page.goto(`/app/studio/${project}/episodes/1/shots`);
  const strip = page.getByTestId("shot-strip-scroll");
  const tiles = strip.locator("[data-shot-id]");
  await tiles.nth(31).waitFor();
  if (await tiles.count() !== 32) throw new Error("Expected a 32-shot episode");
  await settle(page);
  const scroll = await measure(page, async () => {
    await strip.hover();
    for (let i = 0; i < 30; i++) await page.mouse.wheel(0, 100);
  });
  if (await strip.evaluate((node) => node.scrollLeft) === 0) throw new Error("Filmstrip did not scroll");
  const select = await measure(page, async () => {
    for (const index of [30, 27, 23, 20, 17, 14, 11, 7, 3, 0]) {
      const tile = tiles.nth(index);
      await tile.click();
      await strip.locator(`[aria-pressed="true"][data-shot-id="${await tile.getAttribute("data-shot-id")}"]`).waitFor();
    }
  });
  return { scroll, select };
}

async function manuscript(page) {
  const project = await fixture(page.request);
  await page.goto(`/app/studio/${project}/episodes/1/script`);
  const cards = page.locator(".sb-card[data-shot-id]");
  await cards.nth(31).waitFor();
  if (await cards.count() !== 32) throw new Error("Expected a 32-shot episode");
  const input = cards.nth(15).locator("textarea").first();
  await input.focus();
  await settle(page);
  // One real keyboard event per sample. A posted task after rAF observes the
  // completed rendering step, including React updates, layout and paint.
  await input.evaluate(node => {
    const channel = new MessageChannel();
    node.addEventListener("beforeinput", event => {
      window.nextPaint = new Promise(resolve => {
        channel.port1.onmessage = () => resolve(performance.now() - event.timeStamp);
        requestAnimationFrame(() => channel.port2.postMessage(null));
      });
    });
  });
  const samples = [];
  const initial = await input.inputValue();
  for (let i = 0; i < 64; i++) {
    // Vary inter-key spacing so input does not phase-lock to the previous paint.
    await new Promise(resolve => setTimeout(resolve, 45 + (i * 13) % 37));
    await page.keyboard.press("a");
    samples.push(await page.evaluate(() => window.nextPaint));
  }
  if ((await input.inputValue()).length !== initial.length + samples.length || !samples.every(Number.isFinite)) {
    throw new Error("Keystrokes did not reach the manuscript");
  }
  samples.sort((a, b) => a - b);
  const p95 = samples[Math.ceil(samples.length * .95) - 1];
  if (p95 > 16.7) process.exitCode = 1;
  return { shots: 32, samples: samples.length, inputToPaintMs: { p50: samples[31], p95, max: samples.at(-1) } };
}

const scenarios = new Map([["shell", shell], ["filmstrip", filmstrip], ["manuscript", manuscript]]);
const run = scenarios.get(values.scenario);
const baseURL = values["base-url"];
if (!run || !baseURL) throw new Error("Usage: runtime-probe.mjs --base-url <url> --scenario shell|filmstrip|manuscript [--project <name>]");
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
