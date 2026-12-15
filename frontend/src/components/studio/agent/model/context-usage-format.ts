export function formatCompactTokens(tokens: number): string {
  const safe = Math.max(0, Math.round(tokens));
  if (safe >= 1_000_000) {
    const millions = safe / 1_000_000;
    const formatted = millions >= 10 ? Math.round(millions).toString() : millions.toFixed(1).replace(/\.0$/, "");
    return `${formatted}M`;
  }
  if (safe >= 1_000) {
    const thousands = safe / 1_000;
    const formatted = thousands >= 100 ? Math.round(thousands).toString() : thousands.toFixed(1).replace(/\.0$/, "");
    return `${formatted}k`;
  }
  return String(safe);
}
