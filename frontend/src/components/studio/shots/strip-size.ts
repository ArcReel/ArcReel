import { useState, type CSSProperties } from "react";

export const SIZES = ["auto", "s", "m", "l"] as const;
type StripSize = (typeof SIZES)[number];
const KEY = "arcreel_studio_strip_size";

export function useStripSize() {
  const [size, set] = useState<StripSize>(() => SIZES.find((size) => size === localStorage.getItem(KEY)) ?? "auto");
  return { size, setSize: (next: StripSize) => { localStorage.setItem(KEY, next); set(next); } };
}

const STRIP_REM = { s: 3.75, m: 5, l: 7 };

export function stripStyle(size: StripSize, stagePx: number, portrait: boolean) {
  const effective = size === "auto" ? (stagePx >= 1100 ? "l" : stagePx >= 700 ? "m" : "s") : size;
  const height = STRIP_REM[effective];
  const ratio = portrait ? 9 / 16 : 16 / 9;
  return { "--strip-h": `${height}rem`, "--strip-w": `${Math.max(height * ratio, 3.6)}rem` } as CSSProperties;
}
