import { it, expect } from "vitest";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { mkdtempSync, rmSync } from "node:fs";
import {
  saveWindowState,
  restoreWindowState,
  getChromeInsets,
} from "../window-state";
it("restores maximized normal bounds and re-centers after monitor removal", ({
  onTestFinished,
}) => {
  const dir = mkdtempSync(join(tmpdir(), "window-"));
  onTestFinished(() => rmSync(dir, { recursive: true, force: true }));
  const file = join(dir, "bounds.json");
  const primary = { x: 0, y: 0, width: 1920, height: 1080 };
  const secondary = { ...primary, x: -1920 };
  expect(restoreWindowState(file, [primary])).toEqual({
    x: 260,
    y: 90,
    width: 1400,
    height: 900,
    isMaximized: false,
  });
  const state = {
    x: -1800,
    y: 30,
    width: 1500,
    height: 800,
    isMaximized: true,
  };
  saveWindowState(file, state);
  expect(restoreWindowState(file, [primary, secondary])).toEqual(state);
  expect(restoreWindowState(file, [{ ...primary, width: 1200 }])).toEqual({
    ...state,
    width: 1200,
    x: 0,
    y: 140,
  });
  saveWindowState(file, { ...state, x: 1888, width: 10, height: 10 });
  expect(restoreWindowState(file, [primary])).toMatchObject({
    x: 896,
    width: 1024,
    height: 640,
  });
});
it("reserves native controls", () => {
  expect(getChromeInsets("darwin")).toEqual({ left: 78, right: 0, height: 38 });
  expect(getChromeInsets("win32")).toEqual({ left: 0, right: 138, height: 38 });
});
