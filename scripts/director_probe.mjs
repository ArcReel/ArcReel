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
  const result = await page.evaluate(async (data) => {
    const { render } = await import("/probe.mjs");
    return render(document.querySelector("canvas"), data);
  }, spec);
  assert.equal(result.status, "ok");
  const { shots, stats, pixels } = result;
  assert.ok(stats.fps > 0 && stats.captureMs.length >= 8);
  assert.notEqual(shots.dialogue, shots.shoulder);
  assert.equal(shots.dialogue, shots.restored, "switching back must recapture the same camera");
  assert.notDeepEqual(pixels.leftViewport, pixels.rightViewport);
  for (const c of spec.cases) {
    const front = pixels[c.id];
    const reverse = pixels[`${c.id}-reverse`];
    for (const suffix of ["", "-reverse"]) {
      const pass = pixels[`${c.id}${suffix}-z`];
      assert.ok(pass && pass.background === 0, "depth background must be black");
      assert.ok(pass.coverage > 0.98 && pass.spill < 0.02, "depth must register with visible actors");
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
  };
  await writeFile(resolve(out, "browser.json"), JSON.stringify(evidence, null, 2), { flag: "wx" });
  console.log(evidence);
} finally {
  await browser.close();
}
