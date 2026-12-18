import { readFileSync, writeFileSync } from "node:fs";
import {
  DESKTOP_CHROME_HEIGHT,
  type ChromeInsets,
} from "../shared/desktop-bridge";
export interface Bounds {
  x: number;
  y: number;
  width: number;
  height: number;
}
export interface WindowState extends Bounds {
  isMaximized: boolean;
}
export const minimum = { width: 1024, height: 640 };
export function getChromeInsets(platform: string): ChromeInsets {
  return {
    left: platform === "darwin" ? 78 : 0,
    right: platform === "darwin" ? 0 : 138,
    height: DESKTOP_CHROME_HEIGHT,
  };
}
export function saveWindowState(file: string, state: WindowState) {
  writeFileSync(file, JSON.stringify(state));
}
export function restoreWindowState(file: string, areas: Bounds[]): WindowState {
  let previous: WindowState | undefined;
  try {
    const s = JSON.parse(readFileSync(file, "utf8"));
    if ([s.x, s.y, s.width, s.height].every(Number.isSafeInteger)) previous = s;
  } catch {
    /* First run or damaged preference. */
  }
  const area =
    previous &&
    areas.find(
      (a) =>
        previous.x >= a.x &&
        previous.x < a.x + a.width &&
        previous.y >= a.y &&
        previous.y < a.y + a.height,
    );
  const a = area || areas[0];
  const width = Math.min(
    a.width,
    Math.max(minimum.width, previous?.width ?? 1400),
  );
  const height = Math.min(
    a.height,
    Math.max(minimum.height, previous?.height ?? 900),
  );
  return {
    width,
    height,
    x:
      area && previous
        ? Math.min(previous.x, a.x + a.width - width)
        : a.x + Math.floor((a.width - width) / 2),
    y:
      area && previous
        ? Math.min(previous.y, a.y + a.height - height)
        : a.y + Math.floor((a.height - height) / 2),
    isMaximized: previous?.isMaximized === true,
  };
}
