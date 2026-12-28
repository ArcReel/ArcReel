type Part = { kind: "same" | "delete" | "insert"; text: string };

function words(text: string, locale: string) {
  if (typeof Intl.Segmenter === "function") {
    const segmenter = new Intl.Segmenter(locale, { granularity: "word" });
    return Array.from(segmenter.segment(text), part => part.segment);
  }
  return text.match(/[\p{Script=Latin}\p{Script=Cyrillic}\p{M}\p{N}]+|\s+|./gu) ?? [];
}

export function diffWords(before: string, after: string, locale: string) {
  const a = words(before, locale);
  const b = words(after, locale);
  let start = 0, endA = a.length, endB = b.length;
  while (start < endA && a[start] === b[start]) start++;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) { endA--; endB--; }

  // 只计算改动区的最长公共子序列，限制长文本的矩阵大小。
  const rows = endA - start, cols = endB - start;
  if ((rows + 1) * (cols + 1) > 65_536) return null;
  const lengths = Array.from({ length: rows + 1 }, () => new Uint16Array(cols + 1));
  for (let x = rows - 1; x >= 0; x--) {
    for (let y = cols - 1; y >= 0; y--) {
      lengths[x][y] = a[start + x] === b[start + y]
        ? lengths[x + 1][y + 1] + 1
        : Math.max(lengths[x + 1][y], lengths[x][y + 1]);
    }
  }

  const parts: Part[] = [];
  let common = 0;
  function append(kind: Part["kind"], tokens: string[]) {
    if (!tokens.length) return;
    if (kind === "same") common += tokens.filter(token => token.trim()).length;
    const text = tokens.join("");
    const last = parts.at(-1);
    if (last?.kind === kind) last.text += text;
    else parts.push({ kind, text });
  }
  append("same", a.slice(0, start));
  let i = start, j = start;
  while (i < endA && j < endB) {
    if (a[i] === b[j]) {
      append("same", [a[i++]]);
      j++;
    } else if (lengths[i - start + 1][j - start] >= lengths[i - start][j - start + 1]) {
      append("delete", [a[i++]]);
    } else {
      append("insert", [b[j++]]);
    }
  }
  append("delete", a.slice(i, endA));
  append("insert", b.slice(j, endB));
  append("same", a.slice(endA));
  const total = Math.max(a.filter(token => token.trim()).length, b.filter(token => token.trim()).length);
  return { parts, changed: total ? 1 - common / total : 1 };
}
