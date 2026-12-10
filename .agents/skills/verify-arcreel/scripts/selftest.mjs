#!/usr/bin/env node
import { strict as assert } from "node:assert";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { measureContrast, operability, probeFocus, RESTING_MIN, scanTextLeaks } from "./probes.mjs";
import { EXIT, classify, verdict } from "./verdict.mjs";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../../../..");
const { chromium } = createRequire(join(ROOT, "frontend/package.json"))("@playwright/test");

const TEXT = `<body style="margin:0;background:#fff;font:16px sans-serif">
<p style="color:#777">below-aa</p>
<p style="color:rgb(114,120,119)">just-below-aa</p>
<p style="color:#767676">at-aa</p>
<div style="background:oklch(0.2 0 0);padding:8px"><span style="color:oklch(0.35 0 0)">dark-on-dark</span></div>
<div style="background:linear-gradient(#000,#000);padding:8px"><span style="color:rgba(255,255,255,0.4)">translucent-on-gradient</span></div>
<p><span style="color:#fff;background:linear-gradient(90deg,#000 70%,#fff 70%)">split-background white text spanning seventy thirty</span></p>
<p style="background:#f9fafb;padding:4px"><b style="font-size:20px;font-weight:900;color:#16181e">雨夜重逢鬱龘</b></p>
<p style="opacity:0.2"><span style="color:#000">faded-by-ancestor</span></p>
<input aria-label="faint" placeholder="faint-placeholder" style="border:1px solid #ccc;background:#fff;color:#000">
<style>input[aria-label=faint]::placeholder{color:#bbb}</style>
<input aria-label="ghost" placeholder="ghost-placeholder" style="border:1px solid #ccc;background:#fff;color:#000;width:300px">
<style>input[aria-label=ghost]::placeholder{color:#000;opacity:0.15}</style>
<input aria-label="solid" placeholder="solid-placeholder" style="border:1px solid #ccc;background:#fff;color:#000;width:300px">
<style>input[aria-label=solid]::placeholder{color:#000;opacity:1}</style>
<input aria-label="centered-white" placeholder="hidden-center" style="border:1px solid #ccc;background:linear-gradient(90deg,#000 30%,#fff 30%,#fff 70%,#000 70%);text-align:center;color:#000;width:300px">
<style>input[aria-label=centered-white]::placeholder{color:#fff;opacity:1}</style>
</body>`;

const LEAKS = `<body style="margin:0;background:#fff;font:16px sans-serif">
<p>错误 {"detail": "x"}</p><p>值 undefined</p><p>文件 episode_1.json</p><p>lobby_new_project</p>
<p id="l1">任务结果 TaskOutput 已返回</p>
<p id="l2">这是一次 dry run 预演</p>
<p id="l3">已写入 _remaining.txt</p>
<p id="l4">配置位于 .agents/.claude 目录</p>
<pre id="l5">{
  "type": "result",
  "ok": true
}</pre>
<code id="l6">{"status": "failed"}</code>
<pre id="l8">[1, 2, 3]</pre>
<p>正常的中文句子，模型 gemini-2.5-flash，9:16，$0.00，支持 .txt 与 .md 文件，request output payload result userinput</p>
<p id="l7">Dry-Run 完成，返回 ScriptPlanResult</p>
<textarea>{"a": 1} TaskOutput dry run _remaining.txt .agents/.claude</textarea>
<input value="已填内容" placeholder="TaskOutput">
<div data-user-content>TaskOutput dry run _remaining.txt .agents/.claude {"a": 1}</div>
<pre><span data-user-content>TaskOutput 嵌套在 pre 内的用户正文</span></pre>
<div contenteditable="true"><pre>{"draft": "用户正文"}</pre></div>
</body>`;

const CONTROLS = `<body style="margin:0;padding:24px;background:#161618;font:16px sans-serif;color:#eee">
<style>
.glass{display:block;margin:16px 0;width:320px;height:36px;padding:0 12px;border:1px solid rgba(255,255,255,0.03);border-radius:10px;background:#303032;color:#eee;outline:none}
.glass:focus-visible{outline:2px solid #7aa2ff;outline-offset:2px}
.glass.nofocus:focus-visible{outline:none}
.bare{display:block;margin:16px 0;width:320px;height:36px;padding:0 12px;border:0;background:transparent;color:#eee;outline:none}
.bare:focus-visible{outline:2px solid #7aa2ff;outline-offset:2px}
.light{display:block;margin:16px 0;width:320px;height:36px;padding:0 12px;border:1px solid #2a2a2c;border-radius:10px;background:#fafafa;color:#111}
.crisp1px{display:block;margin:16px 0;width:200px;height:36px;padding:0 12px;border:1px solid #303032;background:#222225;color:#eee;outline:none;box-sizing:border-box}
.crisp1px:focus-visible{border-color:#d8e6ff}
</style>
<input class="glass" aria-label="studio-glass" value="已有内容">
<input class="glass nofocus" aria-label="no-focus-ring" value="已有内容">
<textarea class="bare" aria-label="zero-affordance">就地编辑</textarea>
<input class="light" aria-label="solid-light-field" value="浅色实底">
<input class="crisp1px" aria-label="crisp-1px-focus" value="1px 焦点边框">
<button type="button">前按钮</button>
<input class="glass" tabindex="-1" aria-label="not-tabbable" value="不可 Tab 到达">
<button type="button">后按钮</button>
</body>`;

const OPERABILITY = `<body style="margin:0;font:16px sans-serif">
<button id="pe" style="pointer-events:none;margin:40px">穿透按钮</button>
<button id="ok" style="margin:40px">正常按钮</button>
<button id="off" disabled style="pointer-events:none;margin:40px">禁用按钮</button>
<section id="free" style="height:80px;background:#eee">未遮挡主画面</section>
<div style="position:relative">
  <section id="covered" style="height:120px;background:#ddd">被遮挡主画面 <button id="under">下层按钮</button></section>
  <div style="position:absolute;inset:0;background:rgba(0,0,0,.4)"></div>
</div>
</body>`;

const browser = await chromium.launch();
try {
  const context = await browser.newContext({ viewport: { width: 800, height: 600 }, deviceScaleFactor: 1, reducedMotion: "reduce" });
  const page = await context.newPage();
  const contrastOf = async () =>
    page.evaluate(measureContrast, { png: (await page.screenshot()).toString("base64"), maxTargets: 200, restingMin: RESTING_MIN });

  await page.setContent(TEXT);
  const { text } = await contrastOf();
  const entry = (label) => text.find((t) => t.text === label || t.text.startsWith(label));
  const ratioOf = (label) => entry(label)?.ratio;
  assert.ok(ratioOf("below-aa") < 4.5, `#777 应低于 4.5，得 ${ratioOf("below-aa")}`);
  assert.ok(entry("just-below-aa")?.passes === false, `4.498 应按未舍入值判不达标，得 ${JSON.stringify(entry("just-below-aa"))}`);
  assert.ok(ratioOf("at-aa") >= 4.5, `#767676 应达到 4.5，得 ${ratioOf("at-aa")}`);
  assert.ok(ratioOf("dark-on-dark") < 2, `oklch 深底暗字应判低，得 ${ratioOf("dark-on-dark")}`);
  assert.ok(Math.abs(ratioOf("translucent-on-gradient") - 3.66) < 0.1, `半透明字应按真实像素合成，得 ${ratioOf("translucent-on-gradient")}`);
  const split = entry("split-background");
  assert.ok(split.ratio < 4.5 && split.failing_cells > 0, `70% 黑 / 30% 白底上的白字应判失败，得 ${JSON.stringify(split)}`);
  assert.ok(ratioOf("雨夜重逢鬱龘") >= 4.5, `粗体密集 CJK 字形不应被当成背景，得 ${JSON.stringify(entry("雨夜重逢鬱龘"))}`);
  assert.ok(ratioOf("faded-by-ancestor") < 4.5, `祖先 opacity 0.2 的黑字应判低，得 ${ratioOf("faded-by-ancestor")}`);
  assert.ok(ratioOf("placeholder: faint-placeholder") < 4.5, `淡 placeholder 应低于 4.5，得 ${ratioOf("placeholder: faint-placeholder")}`);
  const ghost = entry("placeholder: ghost-placeholder");
  assert.ok(ghost && ghost.ratio < 4.5 && ghost.pseudo_opacity < 0.2, `::placeholder opacity 0.15 应判失败，得 ${JSON.stringify(ghost)}`);
  assert.ok(ratioOf("placeholder: solid-placeholder") >= 4.5, `不透明黑色 placeholder 应通过，得 ${ratioOf("placeholder: solid-placeholder")}`);
  assert.ok(ratioOf("placeholder: hidden-center") < 4.5, `居中白色 placeholder 落在白色背景上应判失败，得 ${ratioOf("placeholder: hidden-center")}`);

  await page.setContent(LEAKS);
  const leaks = await page.evaluate(scanTextLeaks);
  const leakFor = (needle) => leaks.filter((l) => l.text.includes(needle) && !l.text.includes("用户正文"));
  for (const needle of ["Dry-Run 完成", "TaskOutput 已返回", "dry run 预演", "_remaining.txt", ".agents/.claude 目录", '"type": "result"', '"status": "failed"', "[1, 2, 3]"]) {
    assert.ok(leakFor(needle).length > 0, `应命中泄漏：${needle}；实得 ${JSON.stringify(leaks)}`);
  }
  for (const rule of ["raw_json", "js_artifact", "internal_path", "identifier", "internal_term"]) {
    assert.ok(leaks.some((l) => l.rule === rule), `规则 ${rule} 未命中`);
  }
  assert.ok(!leaks.some((l) => l.text.includes("正常的中文句子")), `正常文案被误报：${JSON.stringify(leaks.filter((l) => l.text.includes("正常")))}`);
  assert.ok(!leaks.some((l) => l.text.includes('{"a": 1}') || l.text.includes("用户正文")), "用户撰写内容（textarea、[data-user-content]、contenteditable）不应报泄漏");
  assert.ok(!leaks.some((l) => l.where === "placeholder" && l.text.includes("TaskOutput")), "已填写输入框的隐藏 placeholder 不应报泄漏");

  await page.setContent(CONTROLS);
  const { controls } = await contrastOf();
  const control = (label) => controls.find((c) => c.el.includes(label));
  const focusOf = async (label) => probeFocus(page, `[data-verify-probe="${control(label).probe}"]`, `[data-verify-frame="${control(label).probe}"]`);
  const glass = control("studio-glass");
  assert.ok(glass.resting.ok && glass.resting.fill_ratio > 1.25 && glass.resting.fill_ratio < 1.45, `Studio Glass 内凹输入常态应可辨认（约 1.35），得 ${JSON.stringify(glass.resting)}`);
  const glassFocus = await focusOf("studio-glass");
  assert.ok(glassFocus.visible && glassFocus.method === "keyboard", `Studio Glass 输入的键盘焦点环应可见，得 ${JSON.stringify(glassFocus)}`);
  const removed = control("no-focus-ring");
  assert.ok(removed.resting.ok, "去焦点环的输入常态与 studio-glass 相同");
  const removedFocus = await focusOf("no-focus-ring");
  assert.ok(removedFocus.focusable && removedFocus.measured && !removedFocus.visible, `outline:none 且无其他焦点变化应判失败，得 ${JSON.stringify(removedFocus)}`);
  const bare = control("zero-affordance");
  assert.ok(!bare.resting.ok && bare.resting.cues.length === 0, `无填充、无边线、无 placeholder 的可编辑字段应判常态无线索，得 ${JSON.stringify(bare.resting)}`);
  const hairline = control("solid-light-field");
  assert.ok(hairline.resting.ok, `浅色实底控件常态应可辨认，得 ${JSON.stringify(hairline.resting)}`);
  const crispFocus = await focusOf("crisp-1px-focus");
  assert.ok(crispFocus.visible && crispFocus.method === "keyboard", `200x36 的完整 1px 高对比焦点边框应通过，得 ${JSON.stringify(crispFocus)}`);
  const notTabbableFocus = await focusOf("not-tabbable");
  assert.ok(notTabbableFocus.focusable && !notTabbableFocus.visible && notTabbableFocus.keyboard_reachable === false, `tabindex=-1 不可用脚本聚焦充当键盘可达证据，得 ${JSON.stringify(notTabbableFocus)}`);

  await page.setContent(OPERABILITY);
  const viewport = { width: 800, height: 600 };
  const pe = await operability(page.locator("#pe"), viewport, { role: "cta" });
  assert.ok(!pe.operable && pe.pointer_events === "none", `pointer-events:none 的启用按钮不可操作，得 ${JSON.stringify(pe)}`);
  const ok = await operability(page.locator("#ok"), viewport, { role: "cta" });
  assert.ok(ok.operable && ok.hittable && ok.actionable, `正常按钮应可操作，得 ${JSON.stringify(ok)}`);
  const off = await operability(page.locator("#off"), viewport, { role: "cta" });
  assert.ok(off.disabled && off.unobscured && !off.operable && !off.hittable, `禁用按钮应标记 unobscured=true 且 operable=false，得 ${JSON.stringify(off)}`);
  const free = await operability(page.locator("#free"), viewport, { role: "main" });
  assert.ok(free.hittable, `未遮挡主画面应可命中，得 ${JSON.stringify(free)}`);
  const covered = await operability(page.locator("#covered"), viewport, { role: "main" });
  assert.ok(!covered.hittable, `被浮层遮挡的主画面应判不可命中，得 ${JSON.stringify(covered)}`);
  const under = await operability(page.locator("#under"), viewport, { role: "cta" });
  assert.ok(!under.operable, `被浮层遮挡的按钮应判不可操作，得 ${JSON.stringify(under)}`);

  const f422 = { where: "dark/1440x900", kind: "network_or_console", detail: "HTTP 422 GET /api/v1/projects/p-1/video-capabilities" };
  const f500 = { where: "dark/1440x900", kind: "network_or_console", detail: "HTTP 500 GET /api/v1/projects/p-1/video-capabilities" };
  const fOther = { where: "dark/1440x900", kind: "network_or_console", detail: "HTTP 422 GET /api/v1/projects/p-1/video-capabilities/extra" };
  const fKind = { where: "dark/1440x900", kind: "ui_leak", detail: "HTTP 422 GET /api/v1/projects/p-1/video-capabilities" };
  const split422 = classify([f422, f500, fOther, fKind]);
  assert.deepEqual(split422.baseline.map((b) => b.baseline_id), ["B-3"]);
  assert.equal(split422.blocking.length, 3, "基线只按精确谓词匹配");
  const b2 = { where: "light/1440x900/episode", kind: "control_resting_affordance", detail: { el: "textarea[本集原文]", frame: "self", cues: [] } };
  const b2Elsewhere = { ...b2, where: "light/1440x900/overview" };
  const b2Other = { ...b2, detail: { ...b2.detail, el: "textarea[梗概]" } };
  const b2Result = classify([b2, b2Elsewhere, b2Other]);
  assert.deepEqual(b2Result.baseline.map((b) => [b.baseline_id, b.where]), [["B-2", b2.where]], "B-2 只匹配分集页的本集原文");
  assert.deepEqual(b2Result.blocking.map((b) => b.where), [b2Elsewhere.where, b2Other.where], "其他页面的控件应留在 blocking");
  const units = ["seed", "light/1440x900"];
  assert.equal(verdict({ findings: [f422], requested: units, completed: units }).exit_code, EXIT.PASS);
  assert.equal(verdict({ findings: [f500], requested: units, completed: units }).exit_code, EXIT.BLOCKING);
  assert.equal(verdict({ findings: [], requested: units, completed: ["seed"] }).exit_code, EXIT.INCOMPLETE);
  assert.equal(verdict({ findings: [f500], requested: units, completed: ["seed"], aborted: true }).exit_code, EXIT.UNHEALTHY);
  const passing = verdict({ findings: [f422], requested: units, completed: units });
  assert.deepEqual([passing.status, passing.blocking_count, passing.baseline_count, passing.coverage_complete], ["pass", 0, 1, true]);

  console.log("probes selftest: ok");
} finally {
  await browser.close();
}
