export function scanTextLeaks() {
  const RULES = [
    ["raw_json", /[{[]\s*"[^"\n]{1,40}"\s*:/],
    ["js_artifact", /(?:^|[^\w-])(?:undefined|NaN|null|None|\[object Object\])(?![\w-])/],
    ["error_dump", /Traceback|\bException\b|\b\w*Error:|\bstack trace\b|\berrno\b|\bHTTP \d{3}\b|\bstatus code\b/i],
    ["internal_path", /(?:\/api\/v\d+\/|(?:^|[\s(])(?:lib|server|frontend|projects)\/[\w./-]+|\b[\w-]+\.(?:json|py|tsx?|db|log|ya?ml)\b)/],
    ["identifier", /(?:^|[^\w./-])[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?![\w-])|\b[a-z]+:[a-z]+_[a-z_]+\b/],
  ];
  const SKIP = "input, textarea, code, pre, kbd, samp, [contenteditable], [aria-hidden='true'], [data-user-content]";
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
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const parent = node.parentElement;
    if (!parent || parent.closest(SKIP) || !parent.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
    check(node.textContent ?? "", "text");
  }
  for (const el of document.querySelectorAll("input[placeholder], textarea[placeholder]")) {
    if (el.checkVisibility()) check(el.getAttribute("placeholder") ?? "", "placeholder");
  }
  return hits;
}

export async function measureContrast({ png, maxTargets }) {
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
  const hex = ({ r, g, b }) => `#${[r, g, b].map((c) => Math.round(c).toString(16).padStart(2, "0")).join("")}`;
  const dominant = (rects) => {
    const buckets = new Map();
    for (const rect of rects) {
      const x0 = Math.max(0, Math.floor(rect.left * scale));
      const y0 = Math.max(0, Math.floor(rect.top * scale));
      const x1 = Math.min(bitmap.width, Math.ceil(rect.right * scale));
      const y1 = Math.min(bitmap.height, Math.ceil(rect.bottom * scale));
      if (x1 <= x0 || y1 <= y0) continue;
      const { data } = ctx.getImageData(x0, y0, x1 - x0, y1 - y0);
      for (let i = 0; i < data.length; i += 4) {
        const key = ((data[i] >> 3) << 10) | ((data[i + 1] >> 3) << 5) | (data[i + 2] >> 3);
        const bucket = buckets.get(key) ?? { n: 0, r: 0, g: 0, b: 0 };
        bucket.n += 1;
        bucket.r += data[i];
        bucket.g += data[i + 1];
        bucket.b += data[i + 2];
        buckets.set(key, bucket);
      }
    }
    let best = null;
    for (const bucket of buckets.values()) if (!best || bucket.n > best.n) best = bucket;
    return best && { r: best.r / best.n, g: best.g / best.n, b: best.b / best.n };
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
    const bg = dominant(rects);
    if (!bg) continue;
    const color = parseColor(style.color);
    const fg = over(color, bg, color.a * opacityOf(el));
    const size = parseFloat(style.fontSize);
    const large = size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700);
    const value = ratio(fg, bg);
    text.push({
      el: describe(el),
      text: node.textContent.trim().slice(0, 60),
      ratio: Math.round(value * 100) / 100,
      required: large ? 3 : 4.5,
      fg: hex(fg),
      bg: hex(bg),
    });
  }

  for (const el of document.querySelectorAll("input[placeholder], textarea[placeholder]")) {
    if (el.value || !el.placeholder.trim() || el.disabled || inactive(el.parentElement ?? el)) continue;
    if (!el.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
    const r = el.getBoundingClientRect();
    if (!inViewport(r) || r.width < 8 || r.height < 8) continue;
    const bg = dominant([new DOMRect(r.left + 2, r.top + 2, Math.max(1, r.width - 4), Math.max(1, r.height - 4))]);
    if (!bg) continue;
    const style = getComputedStyle(el, "::placeholder");
    const color = parseColor(style.color);
    const fg = over(color, bg, color.a * opacityOf(el));
    const size = parseFloat(style.fontSize);
    const large = size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700);
    text.push({
      el: describe(el),
      text: `placeholder: ${el.placeholder.trim().slice(0, 48)}`,
      ratio: Math.round(ratio(fg, bg) * 100) / 100,
      required: large ? 3 : 4.5,
      fg: hex(fg),
      bg: hex(bg),
    });
  }

  const controls = [];
  const CONTROL = "input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=file]), textarea, [role=combobox], [data-slot=select-trigger]";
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
  for (const el of document.querySelectorAll(CONTROL)) {
    if (inactive(el.parentElement ?? el) || el.disabled || !el.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
    const { node, border } = frameOf(el);
    if (framed.has(node)) continue;
    framed.add(node);
    const r = node.getBoundingClientRect();
    if (!inViewport(r) || r.width < 8 || r.height < 8) continue;
    const radius = Math.min(parseFloat(getComputedStyle(node).borderTopLeftRadius) || 0, r.width / 4);
    const outside = dominant([
      new DOMRect(r.left + radius, r.top - 4, r.width - 2 * radius, 2),
      new DOMRect(r.left + radius, r.bottom + 2, r.width - 2 * radius, 2),
    ]);
    const inside = dominant([new DOMRect(r.left + 4, r.top + 4, Math.max(1, r.width - 8), Math.max(1, r.height - 8))]);
    if (!outside || !inside) continue;
    const rows = [];
    for (let y = Math.floor(r.top * scale) / scale; border && y < r.top + border; y += 1 / scale) rows.push(y);
    for (let y = Math.floor((r.bottom - border) * scale) / scale; border && y < r.bottom; y += 1 / scale) rows.push(y);
    const edge = rows
      .map((y) => dominant([new DOMRect(r.left + radius, y, r.width - 2 * radius, 1 / scale)]))
      .filter(Boolean)
      .reduce((best, c) => (ratio(c, outside) > ratio(best, outside) ? c : best), inside);
    const value = Math.max(ratio(edge, outside), ratio(inside, outside));
    controls.push({
      el: describe(el),
      frame: node === el ? "self" : describe(node),
      ratio: Math.round(value * 100) / 100,
      required: 3,
      edge: hex(edge),
      fill: hex(inside),
      surround: hex(outside),
    });
  }
  return { text, controls };
}
