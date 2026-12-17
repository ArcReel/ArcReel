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
  const { episodes, characters } = (await detail.json()).project;
  if (values.scenario === "assets") {
    await post("/api/v1/onboarding/seen", {});
    for (let i = 1; i <= 60; i++) {
      const character = `Cast ${String(i).padStart(2, "0")}`;
      if (!Object.hasOwn(characters, character)) {
        await post(`${path}/${name}/characters`, { name: character, description: "Museum guide, midnight blue uniform." });
      }
    }
    return name;
  }
  if (!episodes.some((ep) => ep.episode === 1)) {
    await post(`${path}/${name}/episodes`, { title: "First light", source_text: "Rain falls over the city." });
  }
  if (["shots", "filmstrip", "manuscript", "timeline", "agent-stream"].includes(values.scenario)) {
    const count = values.scenario === "timeline" ? 20 : 32;
    const base = `${path}/${name}`;
    await post("/api/v1/onboarding/seen", {});
    if (!episodes.find((ep) => ep.episode === 1 && ep.script_status === "generated")) await post(`${base}/episodes/1/blank-script`);
    const snapshot = await request.get(`${base}/scripts/episode_1.json`);
    if (!snapshot.ok()) throw new Error(await snapshot.text());
    const { script, revision } = await snapshot.json();
    const segments = script.segments;
    if (segments.length < count) {
      const operations = [];
      let after_id = segments.at(-1)?.segment_id ?? null;
      for (let i = segments.length + 1; i <= count; i++) {
        const segment_id = `E1S${String(i).padStart(2, "0")}`;
        operations.push({ op: "insert_after", after_id, item: {
          segment_id, novel_text: `Rain over the city · ${i}`, duration_seconds: 4, segment_break: false,
          characters_in_segment: [], scenes: [], props: [], image_prompt: "Rain", video_prompt: "Push in",
        } });
        after_id = segment_id;
      }
      await post(`${base}/script-edits`, { episode: 1, expected_revision: revision, operations });
    }
    if (values.scenario === "timeline") {
      const list = await request.get(`${base}/edit-timelines?episode=1`);
      if (!list.ok()) throw new Error(await list.text());
      if (!(await list.json()).timelines.length) {
        await post(`${base}/episodes/1/edit-timelines`, { from: "script", name: "Timeline probe" });
      }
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

async function lobby(page) {
  const request = page.request;
  const path = "/api/v1/projects";
  const response = await request.get(path);
  if (!response.ok()) throw new Error(await response.text());
  const { projects } = await response.json();
  if (projects.length > 24) throw new Error("Use a disposable instance with at most 24 projects");
  const names = new Set(projects.map(project => project.name));
  for (let i = 1; names.size < 24; i++) {
    const name = `studio-lobby-probe-${i}`;
    if (names.has(name)) continue;
    const created = await request.post(path, { data: {
      name, title: `First light · ${i}`, content_mode: "drama", generation_mode: "storyboard",
    } });
    if (!created.ok()) throw new Error(await created.text());
    names.add(name);
  }
  const seen = await request.post("/api/v1/onboarding/seen");
  if (!seen.ok()) throw new Error(await seen.text());

  // Start at the first lobby render. Include the list request, layout, paint and
  // interaction with the mounted search shortcut. Exclude site bootstrap/login.
  await page.addInitScript(() => {
    window.lobbyReady = new Promise(resolve => {
      let start;
      const observer = new MutationObserver(() => {
        if (!document.querySelector('[data-testid="lobby-topbar"]')) return;
        start ??= performance.now();
        const input = document.querySelector('main input[type="search"]');
        if (!input || document.querySelectorAll("main article").length !== 24) return;
        observer.disconnect();
        const check = () => {
          window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", metaKey: true, cancelable: true }));
          if (document.activeElement !== input) return requestAnimationFrame(check);
          requestAnimationFrame(() => resolve(performance.now() - start));
        };
        requestAnimationFrame(check);
      });
      observer.observe(document, { subtree: true, childList: true });
    });
  });
  await page.goto("/app/studio");
  await page.locator("main article").nth(23).waitFor();
  const renderToInteractiveMs = await page.evaluate(() => Promise.race([
    window.lobbyReady, new Promise((_, reject) => setTimeout(() => reject(new Error("Search did not focus")), 3000)),
  ]));
  if (renderToInteractiveMs > 150) process.exitCode = 1;
  return { projects: 24, renderToInteractiveMs };
}

async function timeline(page) {
  const project = await fixture(page.request);
  // Isolate the test document for high-resolution frame timestamps. Chromium's
  // 100 μs clock jitter otherwise reports 16.8 ms even on idle 60 Hz frames.
  await page.route("**/episodes/1/edit", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, headers: {
      ...response.headers(),
      "cross-origin-opener-policy": "same-origin",
      "cross-origin-embedder-policy": "require-corp",
    } });
  });
  await page.goto(`/app/studio/${project}/episodes/1/edit`);
  const clips = page.getByTestId("edit-tracks").locator("[data-clip-id]");
  await clips.nth(19).waitFor();
  if (await clips.count() !== 20) throw new Error("Expected a 20-clip timeline");
  const zoom = page.getByTestId("edit-zoom");
  const slider = await zoom.boundingBox();
  const drag = async (x, y, end, steps) => {
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(end, y, { steps });
    await page.mouse.up();
  };
  await settle(page);
  const zoomDrag = await measure(page, async () => {
    const left = slider.x + 5, right = slider.x + slider.width - 5;
    const y = slider.y + slider.height / 2;
    await drag(left, y, right, 48);
    if (await zoom.inputValue() !== "4") throw new Error("Zoom did not increase");
    await drag(right, y, left, 48);
  });
  if (await zoom.inputValue() !== "0") throw new Error("Zoom did not return to minimum");
  const scrub = await measure(page, async () => {
    const ruler = page.getByTestId("edit-ruler");
    const scroller = page.getByTestId("edit-tracks");
    const last = await clips.last().boundingBox();
    const first = await clips.first().boundingBox();
    const length = last.x + last.width - first.x;
    const viewport = await scroller.boundingBox();
    const y = (await ruler.boundingBox()).y + 8;
    let position = 0;
    while (position < length) {
      await scroller.evaluate((node, x) => { node.scrollLeft = x; }, position);
      const start = (await ruler.boundingBox()).x + position;
      const distance = Math.min(length - position, viewport.x + viewport.width - start - 8);
      if (distance <= 0) throw new Error("No visible ruler");
      await drag(start + (position ? 0 : 2), y, start + distance, Math.ceil(distance / 5));
      position += distance;
    }
    const head = await page.getByTestId("edit-playhead").boundingBox();
    const end = await clips.last().boundingBox();
    if (Math.abs(head.x - end.x - end.width) > 4) throw new Error("Scrub missed the final clip");
  });
  if (Math.max(zoomDrag.frameMs.p95, scrub.frameMs.p95) > 16.7) process.exitCode = 1;
  return { zoomDrag, scrub };
}

// Feed the production SSE decoder a frame-paced stream. No engine credentials or generation needed.
async function agentStream(page) {
  const project = await fixture(page.request);
  const session = { id: "probe", title: "分镜检查", project_name: project, status: "running" };
  await page.route("**/assistant/sessions/probe", route => route.fulfill({ json: { session } }));
  await page.addInitScript(() => {
    const fetchOriginal = window.fetch;
    window.fetch = (url, options) => {
      if (!String(url).includes("/assistant/sessions/probe/entries/stream")) return fetchOriginal(url, options);
      const body = new ReadableStream({
        start(controller) {
          const encoder = new TextEncoder();
          window.emitAgentEvent = (event, data) =>
            controller.enqueue(encoder.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
          window.emitAgentEvent("status", { status: "running" });
          window.emitAgentEvent("entry", { seq: 0, type: "user", uuid: "q", content: [{ type: "text", text: "检查镜头衔接" }] });
          window.emitAgentEvent("draft", {
            draft: { message_id: "stream", content: [{ type: "text", text: "正在检查" }] }, rev: 1,
          });
        },
      });
      return Promise.resolve(new Response(body, { headers: { "Content-Type": "text/event-stream" } }));
    };
  });
  await page.goto(`/app/studio/${project}/episodes/1/shots?session=probe`);
  const panel = page.getByTestId("studio-agent");
  await panel.getByText("正在检查", { exact: false }).first().waitFor();
  await settle(page);
  const stream = await measure(page, async () => {
    await page.evaluate(async () => {
      let seq = 0;
      for (let i = 1; i <= 100; i++) {
        await new Promise(requestAnimationFrame);
        if (i % 8 === 0) {
          const id = `read-${i}`;
          window.emitAgentEvent("entry", { seq: ++seq, uuid: id, type: "assistant", content: [
            { type: "tool_use", id, name: "Read", input: { file_path: `shot-${i}.json` } },
          ] });
          window.emitAgentEvent("entry", { seq: ++seq, uuid: `result-${id}`, type: "tool_result", tool_use_id: id, content: "OK" });
        }
        window.emitAgentEvent("delta", { message_id: "stream", delta_type: "text_delta", block_index: 0, rev: i + 1, text: ` 镜头${i}。` });
      }
    });
    await panel.getByText("镜头100。", { exact: false }).first().waitFor();
  });
  await panel.getByRole("button", { name: /工作记录.*12/ }).click();
  const rows = await panel.getByText(/shot-\d+\.json/).count();
  if (rows !== 12 || !await panel.getByText(Array.from({ length: 100 }, (_, i) => `镜头${i + 1}。`).join(" "), { exact: false }).count()) {
    throw new Error(`Incomplete stream, found ${rows} tool rows`);
  }
  if (stream.longTasks.maxMs > 50) throw new Error(`Agent stream exceeded 50 ms: ${JSON.stringify(stream)}`);
  return { chunks: 100, rows, stream };
}

async function assets(page) {
  const project = await fixture(page.request);
  await page.goto(`/app/studio/${project}/assets`);
  const cards = page.getByTestId("studio-stage").locator("button[data-asset]");
  await cards.nth(59).waitFor();
  if (await cards.count() !== 60) throw new Error("Expected 60 assets");
  const samples = [];
  for (const index of [0, 14, 29, 44, 59]) {
    const card = cards.nth(index);
    await card.scrollIntoViewIfNeeded();
    await settle(page);
    await card.evaluate(node => {
      node.addEventListener("click", event => {
        window.nextPaint = new Promise((resolve, reject) => {
          const channel = new MessageChannel();
          channel.port1.onmessage = () => resolve(performance.now() - event.timeStamp);
          const waitForDetail = () => {
            const inspector = document.querySelector('[data-testid="studio-inspector"]');
            if (inspector?.offsetWidth && inspector.dataset.asset === node.dataset.asset && inspector.querySelector("textarea")) channel.port2.postMessage(null);
            else if (performance.now() - event.timeStamp > 2000) reject(new Error("Inspector did not open"));
            else requestAnimationFrame(waitForDetail);
          };
          requestAnimationFrame(waitForDetail);
        });
      }, { once: true });
    });
    await card.click();
    samples.push(await page.evaluate(() => window.nextPaint));
  }
  const max = Math.max(...samples);
  if (!Number.isFinite(max) || max > 100) process.exitCode = 1;
  return { assets: 60, openToPaintMs: { samples, max } };
}

const scenarios = new Map([["lobby", lobby], ["shots", filmstrip], ["agent-stream", agentStream], ["shell", shell], ["filmstrip", filmstrip], ["manuscript", manuscript], ["timeline", timeline], ["assets", assets]]);
const run = scenarios.get(values.scenario);
const baseURL = values["base-url"];
if (!run || !baseURL) throw new Error("Usage: runtime-probe.mjs --base-url <url> --scenario shell|filmstrip|manuscript|timeline|agent-stream|assets|lobby|shots [--project <name>]");
if ((!values.project || values.scenario === "lobby") && !["localhost", "127.0.0.1", "[::1]"].includes(new URL(baseURL).hostname)) {
  throw new Error("Automatic fixture creation requires a local instance");
}
const browser = await chromium.launch();
try {
  const page = await browser.newPage({ baseURL, viewport: desktop, locale: "zh-CN" });
  console.log(JSON.stringify({ scenario: values.scenario, ...await run(page) }, null, 2));
} finally {
  await browser.close();
}
