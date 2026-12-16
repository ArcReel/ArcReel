// P0 browser check. Run from the repository root; no project files or provider calls.
import assert from "node:assert/strict";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { cpus, totalmem } from "node:os";
import { resolve } from "node:path";

const requireFrontend = createRequire(resolve("frontend/package.json"));
const { chromium } = requireFrontend("@playwright/test");
const spec = JSON.parse(await readFile("tests/fixtures/director/cases.json", "utf8"));
const out = process.argv[2];
assert(out, "Specify a fresh output directory");
const channel = process.env.CHROME_CHANNEL || "chrome";

// Build matched ComfyUI prompts offline. Only the distant branch changes between
// native and zoom; mirroring changes the two controls and all three directions.
async function exportGroundedPair(name, crop) {
  const graph = JSON.parse(await readFile("tests/fixtures/director/qwen-edit-grounded-api.json", "utf8"));
  if (name.endsWith("-reverse")) {
    for (const id of [9, 19]) graph[id].inputs.image = graph[id].inputs.image.replace("depth-grounded", name);
    for (const id of [35, 55, 75]) {
      const input = graph[id].inputs;
      input.prompt = input.prompt.replace(/[左右]/g, (side) => (side === "左" ? "右" : "左"));
    }
  }
  const { x, y, width, height } = crop;
  for (const id of [90, 93, 96, 100]) Object.assign(graph[id].inputs, crop);
  for (const id of [91, 94, 97]) Object.assign(graph[id].inputs, { width: 3 * width, height: 3 * height });
  Object.assign(graph[99].inputs, { width, height });
  Object.assign(graph[84].inputs, { x, y });
  const save = (mode) =>
    writeFile(resolve(out, `${name}-${mode}-api.json`), JSON.stringify(graph, null, 2), { flag: "wx" });
  await save("zoom");
  Object.assign(graph[74].inputs, { samples: ["18", 0], mask: ["73", 0] });
  graph[77].inputs.image = ["72", 0];
  Object.assign(graph[84].inputs, { source: ["79", 0], mask: ["83", 0], x: 0, y: 0 });
  for (let id = 90; id <= 100; id++) delete graph[id];
  await save("native");
}

async function openProbe(browser) {
  const page = await browser.newPage();
  await page.route("**/*", (route) => {
    const file = new URL(route.request().url()).pathname.slice(1);
    if (!file) return route.fulfill({ contentType: "text/html", body: "<!doctype html><canvas></canvas>" });
    if (file === "probe.mjs")
      return route.fulfill({ path: "scripts/director_stage.mjs", contentType: "text/javascript" });
    if (!/^three\.(core|module)\.js$/.test(file)) return route.abort();
    return route.fulfill({ path: `frontend/node_modules/.director-probe/node_modules/three/build/${file}` });
  });
  await page.goto("http://director.invalid/");
  return page;
}

const disabled = await chromium.launch({ channel, args: ["--disable-webgl"] });
try {
  const page = await openProbe(disabled);
  const fallback = await page.evaluate(async () => {
    const { render } = await import("/probe.mjs");
    return render(document.querySelector("canvas"));
  });
  assert.equal(fallback.status, "no-webgl2");
} finally {
  await disabled.close();
}

const browser = await chromium.launch({ channel, args: ["--enable-precise-memory-info"] });
try {
  const page = await openProbe(browser);
  const channels = ["lin", "gu", "su"];
  const result = await page.evaluate(
    async ({ data, channels }) => {
      const { render } = await import("/probe.mjs");
      // Both torsos overlap at the centre of the frame; swap which one is closer.
      for (const near of ["lin", "gu"]) {
        data.cases.push({
          id: `overlap-${near}`,
          actors: { lin: [-0.12, near === "lin" ? 1 : 0, 0], gu: [0.12, near === "gu" ? 1 : 0, 0] },
          camera: { position: [0, 1.2, 4], target: [0, 1.2, 0], fov: 40 },
        });
      }
      const output = await render(document.querySelector("canvas"), data);
      if (output.status !== "ok") return output;
      const { shots } = output;
      const canvas = document.createElement("canvas");
      canvas.width = 1024;
      canvas.height = 576;
      const ctx = canvas.getContext("2d", { willReadFrequently: true });
      const read = async (url) => {
        const image = new Image();
        image.src = url;
        await image.decode();
        ctx.drawImage(image, 0, 0);
        return ctx.getImageData(0, 0, canvas.width, canvas.height).data;
      };
      const result = {};
      for (const key of Object.keys(shots).filter((k) => k.endsWith("-ids"))) {
        const name = key.slice(0, -4);
        const labels = await read(shots[key]);
        const depth = await read(shots[name + "-z"]);
        if (name.startsWith("depth-body")) {
          const original = name.replace("depth-body", "depth-grounded");
          const baseline = await read(shots[original + "-ids"]);
          const z = await read(shots[original + "-z"]);
          for (let i = 0; i < labels.length; i += 4) {
            if (labels[i] !== baseline[i] || labels[i + 2] !== baseline[i + 2])
              throw new Error(`Turning Gu changed another mask in ${name}`);
            if (!labels[i + 1] && !baseline[i + 1] && depth[i] !== z[i])
              throw new Error(`Turning Gu changed unrelated depth in ${name}`);
          }
        }
        const counts = [0, 0, 0];
        const sums = [0, 0, 0];
        const bounds = channels.map(() => ({
          left: canvas.width,
          right: -1,
          top: canvas.height,
          bottom: -1,
        }));
        for (let i = 0; i < labels.length; i += 4) {
          const total = labels[i] + labels[i + 1] + labels[i + 2];
          if (!total && depth[i] === 0) continue;
          if (total !== 255 || !depth[i]) throw new Error(`Mask/depth mismatch in ${key} at ${i / 4}`);
          const channel = labels[i] === 255 ? 0 : labels[i + 1] === 255 ? 1 : labels[i + 2] === 255 ? 2 : -1;
          if (channel < 0) throw new Error(`Mixed masks in ${key}`);
          counts[channel]++;
          const x = (i / 4) % canvas.width;
          const y = Math.floor(i / 4 / canvas.width);
          sums[channel] += x;
          const box = bounds[channel];
          box.left = Math.min(box.left, x);
          box.right = Math.max(box.right, x);
          box.top = Math.min(box.top, y);
          box.bottom = y;
        }
        result[name] = Object.fromEntries(
          channels.map((id, i) => [
            id,
            { count: counts[i], x: sums[i] / (counts[i] || 1), ...(counts[i] ? bounds[i] : {}) },
          ]),
        );
        if (name.startsWith("overlap-")) {
          const near = name.split("-")[1];
          const center = (canvas.width * (canvas.height / 2) + canvas.width / 2) * 4;
          if (labels[center + channels.indexOf(near)] !== 255 || !counts[0] || !counts[1])
            throw new Error(`Wrong occlusion in ${name}`);
        }
      }
      for (const name of Object.keys(shots)) if (name.startsWith("overlap-")) delete shots[name];
      return { ...output, masks: result };
    },
    { data: spec, channels },
  );
  assert.equal(result.status, "ok");
  const { shots, stats, pixels, masks } = result;
  assert.ok(stats.fps > 0 && stats.captureMs.length >= 8);
  assert.notEqual(shots.dialogue, shots.shoulder);
  assert.equal(shots.dialogue, shots.restored, "switching back must recapture the same camera");
  assert.notDeepEqual(pixels.leftViewport, pixels.rightViewport);
  for (const c of spec.cases) {
    const front = pixels[c.id];
    const reverse = pixels[`${c.id}-reverse`];
    for (const suffix of ["", "-reverse"]) {
      const name = c.id + suffix;
      assert.ok(masks[name], `missing instance mask for ${name}`);
      const pass = pixels[`${name}-z`];
      assert.ok(pass && pass.background === 0, "depth background must be black");
      assert.ok(pass.coverage > 0.98 && pass.spill < 0.02, "depth must register with visible actors");
      // Partly covered edge pixels count in depth but may miss the lit colour threshold.
      const edgePixels = Math.round(pass.spill * channels.reduce((n, id) => n + pixels[name][id].count, 0));
      for (const id of channels) {
        const region = masks[name][id];
        const actor = pixels[name][id];
        if (id in c.actors) {
          assert.ok(
            region.count >= actor.count && region.count <= actor.count + edgePixels,
            `${name}: ${id} area`,
          );
          assert.ok(Math.abs(region.x - actor.x) < 3, `${name}: ${id} position`);
        } else assert.equal(region.count, 0);
      }
      if (c.id === "dialogue") assert.ok(Math.abs(pass.lin - pass.gu) < 5);
      else assert.ok(pass.lin > pass.gu + 30, "foreground must be brighter than middle ground");
      if (c.id === "depth") assert.ok(pass.gu > pass.su + 30);
    }
    for (const name of Object.keys(c.actors)) {
      assert.ok(front[name].count > 1000, `missing ${name} in ${c.id}`);
      assert.ok(Math.abs(reverse[name].x + front[name].x - 1023) < 4, `wrong mirror in ${c.id}`);
    }
    assert.ok(front.lin.x < front.gu.x);
    if (c.id === "depth") {
      assert.ok(front.gu.x < front.su.x);
      assert.ok(front.lin.count > front.gu.count && front.gu.count > front.su.count);
    }
    if (c.id === "shoulder") assert.ok(front.lin.count > front.gu.count);
  }
  assert.ok(pixels.portrait.lin.x < pixels.portrait.gu.x);
  assert.ok(masks.depth.su.bottom < 432, "the original off-floor control must remain available");
  for (const name of ["depth-grounded", "depth-grounded-reverse"]) {
    assert.ok(masks[name], `missing calibrated shot: ${name}`);
    const { lin, gu, su } = masks[name];
    assert.ok(
      su.bottom >= 432 + 12 && lin.bottom < 576 - 16,
      "feet must be on the floor and inside the frame",
    );
    assert.ok(lin.bottom > gu.bottom && gu.bottom > su.bottom && lin.count > gu.count && gu.count > su.count);
    const calibration = result.grounding[name];
    // Centre the 3x sampling window on the visible blue mask, on an 8 px grid.
    const width = 192;
    const height = 320;
    const x = 8 * Math.round((su.left + su.right + 1 - width) / 16);
    const y = 8 * Math.round((su.top + su.bottom + 1 - height) / 16);
    assert.ok(x >= 0 && y >= 0 && x + width <= 1024 && y + height <= 576);
    assert.ok(su.left - x >= 24 && x + width - su.right > 24);
    assert.ok(su.top - y >= 24 && y + height - su.bottom > 24);
    for (const other of [lin, gu]) assert.ok(other.right < x || other.left >= x + width);
    calibration.crop = { x, y, width, height };
    assert.ok(Math.abs(calibration.horizonY - 196) < 0.01);
    assert.ok(Math.abs(calibration.feet.su.y - 454) < 0.01);
    for (const id of channels)
      assert.ok(Math.abs(masks[name][id].bottom - calibration.feet[id].y) < 10, `misplaced ${id} in ${name}`);
  }
  const forward = result.grounding["depth-grounded"].crop;
  const reverse = result.grounding["depth-grounded-reverse"].crop;
  assert.deepEqual(reverse, { ...forward, x: 1024 - forward.x - forward.width });
  for (const suffix of ["", "-reverse"]) {
    const base = `depth-grounded${suffix}`;
    const turned = `depth-body${suffix}`;
    assert.ok(masks[turned], `missing body rotation: ${turned}`);
    assert.deepEqual(result.grounding[turned].feet, result.grounding[base].feet);
    assert.equal(result.grounding[turned].horizonY, result.grounding[base].horizonY);
    assert.notEqual(masks[turned].gu.count, masks[base].gu.count);
    assert.ok(Math.abs(masks[turned].gu.x - masks[base].gu.x) < 12);
    assert.ok(Math.abs(result.grounding[turned].yaw - (suffix ? 42.65 : -42.65)) < 0.1);
  }
  for (const name of ["overlap-lin", "overlap-gu"]) assert.ok(masks[name] && masks[`${name}-reverse`]);
  delete shots.restored;
  await mkdir(out, { recursive: true });
  await exportGroundedPair("depth-grounded", forward);
  await exportGroundedPair("depth-grounded-reverse", reverse);
  for (const [name, url] of Object.entries(shots)) {
    const png = Buffer.from(url.split(",")[1], "base64");
    const size = [png.readUInt32BE(16), png.readUInt32BE(20)];
    if (name === "portrait") assert.deepEqual(size, [576, 1024]);
    else if (spec.cases.some((c) => name.startsWith(c.id))) assert.deepEqual(size, [1024, 576]);
    await writeFile(resolve(out, `${name}.png`), png, { flag: "wx" });
  }
  const evidence = {
    browser: browser.version(),
    cpu: cpus()[0].model,
    memoryGiB: totalmem() / 2 ** 30,
    disabledWebGL: "no-webgl2",
    ...stats,
    pixels,
    masks,
    grounding: result.grounding,
  };
  await writeFile(resolve(out, "browser.json"), JSON.stringify(evidence, null, 2), { flag: "wx" });
  console.log(evidence);
} finally {
  await browser.close();
}
