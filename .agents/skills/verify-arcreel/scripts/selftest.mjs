#!/usr/bin/env node
import { strict as assert } from "node:assert";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { measureContrast, scanTextLeaks } from "./probes.mjs";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../../../..");
const { chromium } = createRequire(join(ROOT, "frontend/package.json"))("@playwright/test");

const FIXTURE = `<body style="margin:0;background:#fff;font:16px sans-serif">
<p style="color:#777">below-aa</p>
<p style="color:#767676">at-aa</p>
<div style="background:oklch(0.2 0 0);padding:8px"><span style="color:oklch(0.35 0 0)">dark-on-dark</span></div>
<div style="background:linear-gradient(#000,#000);padding:8px"><span style="color:rgba(255,255,255,0.4)">translucent-on-gradient</span></div>
<p>错误 {"detail": "x"}</p><p>值 undefined</p><p>文件 episode_1.json</p><p>lobby_new_project</p>
<p>正常的中文句子，模型 gemini-2.5-flash，9:16，$0.00</p>
<input aria-label="faint" placeholder="faint-placeholder" style="border:1px solid #eee;background:#fff;color:#000">
<style>input[aria-label=faint]::placeholder{color:#bbb}</style>
<div style="height:24px"></div>
<span style="display:inline-flex;border:1px solid #767676;padding:2px 30px 2px 30px"><input aria-label="grouped" style="border:0;background:transparent"></span>
</body>`;

const browser = await chromium.launch();
try {
  const page = await (await browser.newContext({ viewport: { width: 800, height: 600 } })).newPage();
  await page.setContent(FIXTURE);
  const leaks = await page.evaluate(scanTextLeaks);
  assert.deepEqual(
    [...new Set(leaks.map((l) => l.rule))].sort(),
    ["identifier", "internal_path", "js_artifact", "raw_json"],
  );
  assert.ok(!leaks.some((l) => l.text.includes("正常的中文句子")), "正常文案被误报");

  const png = (await page.screenshot()).toString("base64");
  const { text, controls } = await page.evaluate(measureContrast, { png, maxTargets: 100 });
  const ratioOf = (label) => text.find((t) => t.text === label)?.ratio;
  assert.ok(ratioOf("below-aa") < 4.5, `#777 应低于 4.5，得 ${ratioOf("below-aa")}`);
  assert.ok(ratioOf("at-aa") >= 4.5, `#767676 应达到 4.5，得 ${ratioOf("at-aa")}`);
  assert.ok(ratioOf("dark-on-dark") < 2, `oklch 深底暗字应判低，得 ${ratioOf("dark-on-dark")}`);
  assert.ok(Math.abs(ratioOf("translucent-on-gradient") - 3.66) < 0.1, `半透明字应按真实像素合成，得 ${ratioOf("translucent-on-gradient")}`);
  const placeholder = text.find((t) => t.text === "placeholder: faint-placeholder");
  assert.ok(placeholder && placeholder.ratio < 4.5, `淡 placeholder 应低于 4.5，得 ${placeholder?.ratio}`);
  const control = (label) => controls.find((c) => c.el.includes(label));
  assert.ok(control("faint").ratio < 3, `淡边框输入应低于 3，得 ${control("faint").ratio}`);
  assert.ok(control("grouped").ratio >= 3 && control("grouped").frame !== "self", "输入组应按外框边线取样");
  console.log("probes selftest: ok");
} finally {
  await browser.close();
}
