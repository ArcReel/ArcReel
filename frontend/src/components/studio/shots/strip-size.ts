import { safeLocalStorageGet, safeLocalStorageSet } from "@/utils/storage";
import { useState, type CSSProperties } from "react";

export const SIZES = ["auto", "s", "m", "l"] as const;
type StripSize = (typeof SIZES)[number];
const KEY = "arcreel_studio_strip_size";

export function useStripSize() {
  const [size, set] = useState<StripSize>(() => {
    const saved = safeLocalStorageGet(KEY);
    return SIZES.find((item) => item === saved) ?? "auto";
  });
  const setSize = (next: StripSize) => {
    safeLocalStorageSet(KEY, next);
    set(next);
  };
  return { size, setSize };
}

const STRIP_REM = { s: 3.75, m: 5, l: 7 };

export function stripDimensionsRem(size: StripSize, stagePx: number, ratio: number) {
  const effective = size === "auto" ? (stagePx >= 1100 ? "l" : stagePx >= 700 ? "m" : "s") : size;
  const height = STRIP_REM[effective];
  return { height, width: Math.max(height * ratio, 3.6) };
}

export function stripStyle(size: StripSize, stagePx: number, ratio: number) {
  const { height, width } = stripDimensionsRem(size, stagePx, ratio);
  return { "--strip-h": `${height}rem`, "--strip-w": `${width}rem` } as CSSProperties;
}
