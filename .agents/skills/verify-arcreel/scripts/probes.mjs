
export const RESTING_MIN = 1.1;
export const FOCUS_CHANGE_MIN = 1.5;
export const FOCUS_STRONG = 3;

export function scanTextLeaks() {
  const RULES = [
    ["raw_json", /[{[]\s*"[^"\n]{1,40}"\s*:/],
    ["js_artifact", /(?:^|[^\w-])(?:undefined|NaN|null|None|\[object Object\])(?![\w-])/],
    ["error_dump", /Traceback|\bException\b|\b\w*Error:|\bstack trace\b|\berrno\b|\bHTTP \d{3}\b|\bstatus code\b/i],
    [
      "internal_term",
      /\b(?:TaskOutput|TaskCreate|TodoWrite|tool_use|tool_result|stdout|stderr)\b|\b[A-Z][a-z]+(?:[A-Z][a-z0-9]+)+(?:Output|Input|Result|Request|Response|Payload|Exception)\b/,
    ],
    ["internal_term", /\bdry[\s_-]?run\b/i],
    [
      "internal_path",
      /\/api\/v\d+\/|(?:^|[\s(])(?:lib|server|frontend|projects|scripts|alembic)\/[\w./-]+|(?:^|[^\w.])\.(?:agents|claude|codex|cursor|git|venv)(?:\/|\b)|\b[\w-]+\.(?:json|jsonl|py|tsx?|mjs|js|db|sqlite|log|ya?ml|toml|txt|md|csv|sh|env)\b/,
    ],
    ["identifier", /(?:^|[^\w./-])[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?![\w-])|\b[a-z]+:[a-z]+_[a-z_]+\b/],
  ];
  const EXEMPT = "input, textarea, [contenteditable]:not([contenteditable='false']), [data-user-content], [aria-hidden='true']";
  const hits = [];
  const seen = new Set();
  const check = (text, where) => {
    const value = text.replace(/\s+/g, " ").trim();
    if (!value || seen.has(value + where)) return;
    seen.add(value + where);
    for (const [rule, pattern] of RULES) {
      const match = pattern.exec(value);
      if (match) hits.push({ rule, match: match[0].trim(), text: value.slice(0, 160), where });
    }
  };
  const blocks = new Set();
  for (const block of document.querySelectorAll("pre, code")) {
    if (block.closest(EXEMPT) || block.parentElement?.closest("pre, code")) continue;
    if (!block.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
    blocks.add(block);
    const parts = [];
    const bw = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
    for (let n = bw.nextNode(); n; n = bw.nextNode()) {
      const p = n.parentElement;
      if (!p || p.closest(EXEMPT)) continue;
      if (!p.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
      parts.push(n.textContent ?? "");
    }
    const raw = parts.join("");
    const before = hits.length;
    check(raw, block.tagName.toLowerCase());
    const trimmed = raw.replace(/\s+/g, " ").trim();
    if (hits.length === before && /^[\[{]/.test(trimmed)) {
      try {
        const parsed = JSON.parse(trimmed);
        if (parsed && typeof parsed === "object") {
          hits.push({ rule: "raw_json", match: trimmed.slice(0, 40), text: trimmed.slice(0, 160), where: block.tagName.toLowerCase() });
        }
      } catch {}
    }
  }
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const parent = node.parentElement;
    if (!parent || parent.closest(EXEMPT) || [...blocks].some((b) => b.contains(parent))) continue;
    if (!parent.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
    check(node.textContent ?? "", "text");
  }
  for (const el of document.querySelectorAll("input[placeholder], textarea[placeholder]")) {
    if (!el.value && el.checkVisibility()) check(el.getAttribute("placeholder") ?? "", "placeholder");
  }
  return hits;
}

export async function measureContrast({ png, maxTargets, restingMin }) {
  const bytes = Uint8Array.from(atob(png), (c) => c.charCodeAt(0));
  const bitmap = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
  const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(bitmap, 0, 0);
  const scale = bitmap.width / window.innerWidth;

  const swatch = new OffscreenCanvas(1, 1).getContext("2d", { willReadFrequently: true });
  const colors = new Map();
  const parseColor = (value) => {
    if (!colors.has(value)) {
      swatch.clearRect(0, 0, 1, 1);
      swatch.fillStyle = value;
      swatch.fillRect(0, 0, 1, 1);
      const [r, g, b, a] = swatch.getImageData(0, 0, 1, 1).data;
      colors.set(value, a === 0 ? { r: 0, g: 0, b: 0, a: 0 } : { r, g, b, a: a / 255 });
    }
    return colors.get(value);
  };
  const luminance = ({ r, g, b }) => {
    const lin = (c) => {
      const s = c / 255;
      return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
    };
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
  };
  const ratio = (a, b) => {
    const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  };
  const over = (fg, bg, alpha) => ({
    r: fg.r * alpha + bg.r * (1 - alpha),
    g: fg.g * alpha + bg.g * (1 - alpha),
    b: fg.b * alpha + bg.b * (1 - alpha),
  });
  const round = (v) => Math.round(v * 100) / 100;
  const hex = ({ r, g, b }) => `#${[r, g, b].map((c) => Math.round(c).toString(16).padStart(2, "0")).join("")}`;
  const buckets = (rect) => {
    const x0 = Math.max(0, Math.floor(rect.left * scale));
    const y0 = Math.max(0, Math.floor(rect.top * scale));
    const x1 = Math.min(bitmap.width, Math.ceil(rect.right * scale));
    const y1 = Math.min(bitmap.height, Math.ceil(rect.bottom * scale));
    if (x1 <= x0 || y1 <= y0) return [];
    const { data } = ctx.getImageData(x0, y0, x1 - x0, y1 - y0);
    const map = new Map();
    for (let i = 0; i < data.length; i += 4) {
      const key = ((data[i] >> 3) << 10) | ((data[i + 1] >> 3) << 5) | (data[i + 2] >> 3);
      const bucket = map.get(key) ?? { n: 0, r: 0, g: 0, b: 0 };
      bucket.n += 1;
      bucket.r += data[i];
      bucket.g += data[i + 1];
      bucket.b += data[i + 2];
      map.set(key, bucket);
    }
    const total = data.length / 4;
    return [...map.values()]
      .sort((a, b) => b.n - a.n)
      .map((k) => ({ r: k.r / k.n, g: k.g / k.n, b: k.b / k.n, share: k.n / total }));
  };
  const dominant = (rect) => buckets(rect)[0] ?? null;
  const cellBackground = (rect, fg) => {
    const list = buckets(rect);
    if (list.length === 0) return null;
    const distinct = list.filter((b) => ratio(b, fg) >= 1.15);
    const share = distinct.reduce((sum, b) => sum + b.share, 0);
    return share >= 0.15 ? distinct[0] : list[0];
  };
  const opacityOf = (el) => {
    let alpha = 1;
    for (let node = el; node; node = node.parentElement) alpha *= Number(getComputedStyle(node).opacity);
    return alpha;
  };
  const describe = (el) => {
    const label =
      el.getAttribute("aria-label") ||
      el.labels?.[0]?.textContent?.trim() ||
      el.getAttribute("placeholder") ||
      el.getAttribute("data-slot") ||
      el.className?.toString().split(" ")[0] ||
      "";
    return `${el.tagName.toLowerCase()}${label ? `[${label.slice(0, 40)}]` : ""}`;
  };
  const inViewport = (r) => r.width > 0 && r.height > 0 && r.right > 0 && r.bottom > 0 && r.left < innerWidth && r.top < innerHeight;
  const inactive = (el) =>
    el.closest("[inert], [aria-hidden='true'], [disabled], [aria-disabled='true'], input, textarea, select, option");
  const gridRatios = (rects, fg, alpha, fontSize) => {
    const cells = [];
    for (const rect of rects) {
      const width = Math.max(12, fontSize * 1.5);
      const cols = Math.max(1, Math.round(rect.width / width));
      for (let c = 0; c < cols; c += 1) {
        const cell = new DOMRect(rect.left + (c * rect.width) / cols, rect.top, rect.width / cols, rect.height);
        if (!inViewport(cell)) continue;
        const bg = cellBackground(cell, fg);
        if (!bg) continue;
        const composite = over(fg, bg, alpha);
        cells.push({ value: ratio(composite, bg), fg: composite, bg });
      }
    }
    if (cells.length === 0) return null;
    cells.sort((a, b) => a.value - b.value);
    const low = cells[Math.floor(0.1 * (cells.length - 1))];
    return { ratio: low.value, min: cells[0].value, cells: cells.length, low, worst: cells[0], all: cells };
  };
  const large = (style) => {
    const size = parseFloat(style.fontSize);
    return size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700);
  };

  const text = [];
  const seen = new Set();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node && text.length < maxTargets; node = walker.nextNode()) {
    const el = node.parentElement;
    if (!el || !node.textContent?.trim() || inactive(el)) continue;
    if (!el.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    const rects = [...range.getClientRects()].filter(inViewport);
    if (rects.length === 0) continue;
    const key = `${node.textContent.trim()}@${Math.round(rects[0].left)},${Math.round(rects[0].top)}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const style = getComputedStyle(el);
    const color = parseColor(style.color);
    const alpha = color.a * opacityOf(el);
    const required = large(style) ? 3 : 4.5;
    const grid = gridRatios(rects, color, alpha, parseFloat(style.fontSize));
    if (!grid) continue;
    text.push({
      el: describe(el),
      text: node.textContent.trim().slice(0, 60),
      ratio: round(grid.ratio),
      passes: grid.ratio >= required,
      min_ratio: round(grid.min),
      cells: grid.cells,
      failing_cells: grid.all.filter((c) => c.value < required).length,
      required,
      opacity: round(alpha),
      fg: hex(grid.low.fg),
      bg: hex(grid.low.bg),
      worst_bg: hex(grid.worst.bg),
    });
  }

  const placeholderRatio = new Map();
  const measurer = new OffscreenCanvas(1, 1).getContext("2d");
  for (const el of document.querySelectorAll("input[placeholder], textarea[placeholder]")) {
    if (el.value || !el.placeholder.trim() || el.disabled || inactive(el.parentElement ?? el)) continue;
    if (!el.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
    const r = el.getBoundingClientRect();
    if (!inViewport(r) || r.width < 8 || r.height < 8) continue;
    const own = getComputedStyle(el);
    const style = getComputedStyle(el, "::placeholder");
    const color = parseColor(style.color);
    const pseudoOpacity = Number(style.opacity || 1);
    const alpha = color.a * pseudoOpacity * opacityOf(el);
    measurer.font = `${style.fontStyle} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    const left = r.left + parseFloat(own.borderLeftWidth) + parseFloat(own.paddingLeft);
    const top = r.top + parseFloat(own.borderTopWidth) + parseFloat(own.paddingTop);
    const contentWidth = r.right - parseFloat(own.borderRightWidth) - parseFloat(own.paddingRight) - left;
    const contentHeight = r.bottom - parseFloat(own.borderBottomWidth) - parseFloat(own.paddingBottom) - top;
    const lineHeight = parseFloat(own.lineHeight) || parseFloat(style.fontSize) * 1.3;
    const width = Math.min(contentWidth, measurer.measureText(el.placeholder.trim()).width);
    const height = el.tagName === "TEXTAREA" ? Math.min(contentHeight, lineHeight) : contentHeight;
    if (width < 1 || height < 1) continue;
    const required = large(style) ? 3 : 4.5;
    const align = own.textAlign;
    const boxLeft =
      align === "center"
        ? left + Math.max(0, (contentWidth - width) / 2)
        : align === "right" || align === "end"
          ? left + Math.max(0, contentWidth - width)
          : left;
    const grid = gridRatios([new DOMRect(boxLeft, top, width, height)], color, alpha, parseFloat(style.fontSize));
    if (!grid) continue;
    placeholderRatio.set(el, grid.ratio);
    text.push({
      el: describe(el),
      text: `placeholder: ${el.placeholder.trim().slice(0, 48)}`,
      ratio: round(grid.ratio),
      passes: grid.ratio >= required,
      min_ratio: round(grid.min),
      cells: grid.cells,
      failing_cells: grid.all.filter((c) => c.value < required).length,
      required,
      opacity: round(alpha),
      pseudo_opacity: pseudoOpacity,
      fg: hex(grid.low.fg),
      bg: hex(grid.low.bg),
      worst_bg: hex(grid.worst.bg),
    });
  }

  for (const node of document.querySelectorAll("[data-verify-probe]")) node.removeAttribute("data-verify-probe");
  for (const node of document.querySelectorAll("[data-verify-frame]")) node.removeAttribute("data-verify-frame");
  const controls = [];
  const CONTROL =
    "input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=file]):not([type=range]), textarea, select, [contenteditable]:not([contenteditable='false']), [role=combobox], [role=textbox], [data-slot=select-trigger]";
  const frameOf = (el) => {
    const own = el.getBoundingClientRect();
    const chain = [];
    for (let node = el; node && chain.length < 4; node = node.parentElement) {
      const r = node.getBoundingClientRect();
      if (r.left < own.left - 48 || r.right > own.right + 48 || r.top < own.top - 72 || r.bottom > own.bottom + 72) break;
      chain.push({ node, style: getComputedStyle(node) });
    }
    const bordered = chain.find(({ style }) => parseFloat(style.borderTopWidth) >= 1 && parseColor(style.borderTopColor).a > 0);
    if (bordered) return { node: bordered.node, border: parseFloat(bordered.style.borderTopWidth) };
    const filled = chain.find(({ style }) => parseColor(style.backgroundColor).a > 0);
    return { node: (filled ?? chain[0]).node, border: 0 };
  };
  const framed = new Set();
  const minimum = restingMin ?? 1.1;
  for (const el of document.querySelectorAll(CONTROL)) {
    if (inactive(el.parentElement ?? el) || el.disabled || !el.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
    if (el.parentElement?.closest(CONTROL)) continue;
    const { node, border } = frameOf(el);
    if (framed.has(node)) continue;
    framed.add(node);
    const r = node.getBoundingClientRect();
    if (!inViewport(r) || r.width < 8 || r.height < 8) continue;
    const radius = Math.min(parseFloat(getComputedStyle(node).borderTopLeftRadius) || 0, r.width / 4, r.height / 2);
    const across = (y, h) => new DOMRect(r.left + radius, y, Math.max(1, r.width - 2 * radius), h);
    const down = (x, w) => new DOMRect(x, r.top + radius, w, Math.max(1, r.height - 2 * radius));
    const surroundBuckets = [across(r.top - 7, 2), across(r.bottom + 5, 2), down(r.left - 7, 2), down(r.right + 5, 2)]
      .map(dominant)
      .filter(Boolean);
    const fill = dominant(new DOMRect(r.left + 4, r.top + 4, Math.max(1, r.width - 8), Math.max(1, r.height - 8)));
    if (surroundBuckets.length === 0 || !fill) continue;
    surroundBuckets.sort((a, b) => b.share - a.share);
    const surround = surroundBuckets[0];
    const step = 1 / scale;
    const bw = Math.max(border, 1);
    // 分数坐标上的一像素边框要逐物理像素采样。否则向外取整会把边框与相邻底色合并，众数可能只剩底色。
    const snap = (value) => Math.round(value * scale) / scale;
    const edges = [];
    for (let d = -2; d < bw + 1; d += step) {
      edges.push(across(snap(r.top) + d, step), across(snap(r.bottom) - step - d, step), down(snap(r.left) + d, step), down(snap(r.right) - step - d, step));
    }
    let edge = fill;
    let edgeRatio = 0;
    for (const sample of edges.map(dominant).filter(Boolean)) {
      const value = ratio(sample, surround);
      if (value > edgeRatio) [edge, edgeRatio] = [sample, value];
    }
    const fillRatio = ratio(fill, surround);
    const placeholder = placeholderRatio.get(el);
    const cues = [];
    if (fillRatio >= minimum) cues.push("fill");
    if (edgeRatio >= minimum) cues.push("edge");
    if (placeholder !== undefined && placeholder >= 3) cues.push("placeholder");
    const probe = controls.length;
    el.setAttribute("data-verify-probe", String(probe));
    node.setAttribute("data-verify-frame", String(probe));
    controls.push({
      probe,
      el: describe(el),
      frame: node === el ? "self" : describe(node),
      resting: {
        ok: cues.length > 0,
        cues,
        ratio: round(Math.max(fillRatio, edgeRatio)),
        fill_ratio: round(fillRatio),
        edge_ratio: round(edgeRatio),
        placeholder_ratio: placeholder === undefined ? null : round(placeholder),
        required: minimum,
        edge: hex(edge),
        fill: hex(fill),
        surround: hex(surround),
      },
    });
  }
  return { text, controls };
}

export async function compareFocus({ rest, focus, cssWidth, changeMin, strongMin }) {
  const decode = async (png) => {
    const bytes = Uint8Array.from(atob(png), (c) => c.charCodeAt(0));
    const bitmap = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
    const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(bitmap, 0, 0);
    return ctx.getImageData(0, 0, bitmap.width, bitmap.height);
  };
  const [a, b] = await Promise.all([decode(rest), decode(focus)]);
  if (a.width !== b.width || a.height !== b.height) return { comparable: false };
  const lin = (c) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  const lum = (d, i) => 0.2126 * lin(d[i]) + 0.7152 * lin(d[i + 1]) + 0.0722 * lin(d[i + 2]);
  let changed = 0;
  let strong = 0;
  let max = 1;
  for (let i = 0; i < a.data.length; i += 4) {
    const [hi, lo] = [lum(a.data, i), lum(b.data, i)].sort((x, y) => y - x);
    const value = (hi + 0.05) / (lo + 0.05);
    if (value >= changeMin) changed += 1;
    if (value >= strongMin) strong += 1;
    if (value > max) max = value;
  }
  const px = (a.width / cssWidth) ** 2;
  return { comparable: true, changed_area: changed / px, strong_area: strong / px, max_ratio: Math.round(max * 100) / 100 };
}


async function settleFrames(page) {
  await page.evaluate(async () => {
    const running = document.getAnimations().filter((a) => a.playState === "running" && a.effect?.getComputedTiming().iterations !== Infinity);
    await Promise.race([Promise.all(running.map((a) => a.finished.catch(() => {}))), new Promise((r) => setTimeout(r, 1500))]);
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  });
}

export async function operability(locator, viewport, { role }) {
  const box = await locator.boundingBox();
  if (!box) return { visible: false, operable: false, hittable: false };
  const inside = box.x >= -1 && box.y >= -1 && box.x + box.width <= viewport.width + 1 && box.y + box.height <= viewport.height + 1;
  const probe = await locator.evaluate((el, points) => {
    const describe = (node) =>
      node ? `${node.tagName.toLowerCase()}${node.id ? `#${node.id}` : ""}${node.getAttribute("aria-label") ? `[${node.getAttribute("aria-label")}]` : ""}` : null;
    const r = el.getBoundingClientRect();
    const hits = [];
    for (const [fx, fy] of points) {
      const x = r.left + r.width * fx;
      const y = r.top + r.height * fy;
      if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue;
      const top = document.elementFromPoint(x, y);
      hits.push({ at: [fx, fy], own: Boolean(top && (top === el || el.contains(top))), ancestor: Boolean(top && top !== el && top.contains(el)), top: describe(top) });
    }
    return {
      disabled: el.matches(":disabled") || el.getAttribute("aria-disabled") === "true",
      pointer_events: getComputedStyle(el).pointerEvents,
      hits,
    };
  }, role === "main" ? [[0.5, 0.5], [0.25, 0.25], [0.75, 0.25], [0.25, 0.75], [0.75, 0.75]] : [[0.5, 0.5]]);
  const center = probe.hits[0];
  const result = { visible: true, inside, role, ...probe, box: Object.fromEntries(Object.entries(box).map(([k, v]) => [k, Math.round(v)])) };
  if (role === "main") {
    result.hittable = probe.hits.length > 0 && probe.hits.every((h) => h.own);
    result.operable = result.hittable;
    return result;
  }
  if (probe.disabled) {
    result.unobscured = Boolean(center && (center.own || center.ancestor));
    result.hittable = false;
    result.operable = false;
    return result;
  }
  const actionable = inside ? await locator.click({ trial: true, timeout: 2_000 }).then(() => true, () => false) : false;
  result.actionable = actionable;
  result.hittable = probe.pointer_events !== "none" && Boolean(center?.own) && actionable;
  result.operable = result.hittable;
  return result;
}

export async function probeFocus(page, selector, frameSelector) {
  const target = page.locator(selector);
  const frame = page.locator(frameSelector ?? selector);
  const style = await page.addStyleTag({
    content: "*, *::before, *::after { caret-color: transparent !important; } *::selection { background: transparent !important; color: inherit !important; }",
  });
  try {
    const tabbable = await target.evaluate((el) => el.tabIndex >= 0);
    await target.evaluate((el) => el.focus());
    const focused = () => target.evaluate((el) => el === document.activeElement || el.contains(document.activeElement));
    if (!(await focused())) return { focusable: false };
    if (!tabbable) {
      return {
        focusable: true,
        keyboard_reachable: false,
        measured: false,
        visible: false,
        method: "programmatic",
        reason: "控件不可经键盘 Tab 到达（tabIndex < 0）",
      };
    }
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    await settleFrames(page);
    if (!(await focused())) {
      await page.keyboard.press("Tab");
      await page.keyboard.press("Shift+Tab");
      await settleFrames(page);
    }
    const method = "keyboard";
    if (!(await focused())) {
      return {
        focusable: true,
        keyboard_reachable: false,
        measured: false,
        visible: false,
        method: "programmatic",
        reason: "键盘 Tab/Shift+Tab 无法到达目标控件",
      };
    }
    await target.evaluate((el) => {
      const field = document.activeElement;
      if (field instanceof HTMLInputElement || field instanceof HTMLTextAreaElement) {
        try {
          field.setSelectionRange(field.value.length, field.value.length);
        } catch {}
      }
    });
    await settleFrames(page);
    const rect = await frame.evaluate((el) => {
      const r = el.getBoundingClientRect();
      return { x: r.left, y: r.top, width: r.width, height: r.height };
    });
    const viewport = page.viewportSize();
    const x = Math.max(0, Math.floor(rect.x - 8));
    const y = Math.max(0, Math.floor(rect.y - 8));
    const clip = { x, y, width: Math.min(viewport.width, Math.ceil(rect.x + rect.width + 8)) - x, height: Math.min(viewport.height, Math.ceil(rect.y + rect.height + 8)) - y };
    if (clip.width < 4 || clip.height < 4) return { focusable: true, measured: false, reason: "外框不在视口内" };
    const focusShot = await page.screenshot({ clip });
    if (!(await focused())) return { focusable: true, measured: false, method, reason: "截图期间焦点离开目标" };
    await page.evaluate(() => document.activeElement instanceof HTMLElement && document.activeElement.blur());
    await settleFrames(page);
    const moved = await frame.evaluate((el, before) => {
      const r = el.getBoundingClientRect();
      return Math.abs(r.left - before.x) > 0.5 || Math.abs(r.top - before.y) > 0.5;
    }, rect);
    if (moved) return { focusable: true, measured: false, reason: "失焦后控件位移，无法逐像素比较" };
    const restShot = await page.screenshot({ clip });
    const diff = await page.evaluate(compareFocus, {
      rest: restShot.toString("base64"),
      focus: focusShot.toString("base64"),
      cssWidth: clip.width,
      changeMin: FOCUS_CHANGE_MIN,
      strongMin: FOCUS_STRONG,
    });
    const rawPerimeter = 2 * (rect.width + rect.height) - 4;
    const requiredArea = Math.max(16, Math.round(rawPerimeter * 0.9));
    return {
      focusable: true,
      measured: diff.comparable,
      method,
      visible: diff.comparable && diff.changed_area >= requiredArea,
      changed_area: Math.round(diff.changed_area),
      required_area: requiredArea,
      strong_area: Math.round(diff.strong_area ?? 0),
      wcag_2_4_13: diff.comparable && diff.strong_area >= 2 * rawPerimeter,
      max_ratio: diff.max_ratio,
      clip,
    };
  } finally {
    await style.evaluate((node) => node.remove()).catch(() => {});
    await page.evaluate(() => document.activeElement instanceof HTMLElement && document.activeElement.blur()).catch(() => {});
  }
}
