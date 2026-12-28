// @vitest-environment jsdom
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useIsMobile } from "./useIsMobile";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("tracks crossings between 767px and 768px", () => {
  const media = Object.assign(new EventTarget(), { matches: false });
  vi.stubGlobal("matchMedia", (query: string) => query === "(max-width: 767px)" ? media : undefined);

  const { result } = renderHook(useIsMobile);
  expect(result.current).toBe(false);
  media.matches = true;
  act(() => { media.dispatchEvent(new Event("change")); });
  expect(result.current).toBe(true);
  media.matches = false;
  act(() => { media.dispatchEvent(new Event("change")); });
  expect(result.current).toBe(false);
});

it("defaults to desktop when matchMedia is unavailable", () => {
  vi.stubGlobal("matchMedia", undefined);
  expect(renderHook(useIsMobile).result.current).toBe(false);
});
