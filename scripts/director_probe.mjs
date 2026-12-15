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
        const counts = [0, 0, 0];
        const sums = [0, 0, 0];
        for (let i = 0; i < labels.length; i += 4) {
          const total = labels[i] + labels[i + 1] + labels[i + 2];
          if (!total && depth[i] === 0) continue;
          if (total !== 255 || !depth[i]) throw new Error(`Mask/depth mismatch in ${key} at ${i / 4}`);
          const channel = labels[i] === 255 ? 0 : labels[i + 1] === 255 ? 1 : labels[i + 2] === 255 ? 2 : -1;
          if (channel < 0) throw new Error(`Mixed masks in ${key}`);
          counts[channel]++;
          sums[channel] += (i / 4) % canvas.width;
        }
        result[name] = Object.fromEntries(
          channels.map((id, i) => [id, { count: counts[i], x: sums[i] / (counts[i] || 1) }]),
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
  for (const name of ["overlap-lin", "overlap-gu"]) assert.ok(masks[name] && masks[`${name}-reverse`]);
  delete shots.restored;
  await mkdir(out, { recursive: true });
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
  };
  await writeFile(resolve(out, "browser.json"), JSON.stringify(evidence, null, 2), { flag: "wx" });
  console.log(evidence);
} finally {
  await browser.close();
}
