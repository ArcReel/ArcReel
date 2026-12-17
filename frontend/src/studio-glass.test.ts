import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setStudioGlassPreference, useStudioGlassReduced, useStudioGlassScope } from "@/studio-glass";

const root = document.documentElement;

function stubSystem(matches: (query: string) => boolean) {
  const listeners = new Set<() => void>();
  vi.stubGlobal("matchMedia", (query: string) => ({
    get matches() {
      return matches(query);
    },
    media: query,
    addEventListener: (_: string, fn: () => void) => listeners.add(fn),
    removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
  }));
  return { fire: () => listeners.forEach((fn) => fn()) };
}

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

describe("Studio Glass 作用域", () => {
  it("只在挂载期间标记 <html>，路由切换时新旧根重叠也到最后一个卸载才移除", () => {
    const first = renderHook(() => useStudioGlassScope());
    const second = renderHook(() => useStudioGlassScope());
    expect(root).toHaveAttribute("data-studio-glass");
    expect(root).toHaveAttribute("data-sg-transparency", "full");
    expect(root).toHaveAttribute("data-sg-motion", "full");

    first.unmount();
    expect(root).toHaveAttribute("data-studio-glass");

    second.unmount();
    expect(root).not.toHaveAttribute("data-studio-glass");
    expect(root).not.toHaveAttribute("data-sg-transparency");
    expect(root).not.toHaveAttribute("data-sg-motion");
  });

  it("手动选择优先于系统设置，恢复跟随系统时立即同步", () => {
    let systemReducesMotion = false;
    const system = stubSystem((query) => query.includes("reduced-motion") && systemReducesMotion);
    const scope = renderHook(() => useStudioGlassScope());
    const motion = renderHook(() => useStudioGlassReduced("motion"));
    expect(motion.result.current).toBe(false);

    act(() => {
      systemReducesMotion = true;
      system.fire();
    });
    expect(motion.result.current).toBe(true);
    expect(root).toHaveAttribute("data-sg-motion", "reduce");
    expect(root).toHaveAttribute("data-sg-transparency", "full");

    act(() => setStudioGlassPreference("motion", "full"));
    expect(motion.result.current).toBe(false);
    expect(root).toHaveAttribute("data-sg-motion", "full");
    act(() => setStudioGlassPreference("motion", "system"));
    expect(motion.result.current).toBe(true);

    act(() => setStudioGlassPreference("transparency", "reduce"));
    expect(root).toHaveAttribute("data-sg-transparency", "reduce");
    expect(window.localStorage.getItem("arcreel_reduce_transparency")).toBe("reduce");

    motion.unmount();
    scope.unmount();
  });
});

it("uses SegmentedControl instead of custom Studio switch classes", () => {
  const files = import.meta.glob<string>(["./components/studio/**/*.{tsx,ts,css}", "./css/**/*.css"], {
    eager: true, query: "?raw", import: "default",
  });
  expect(Object.entries(files).filter(([, text]) => /[.\s"'`][\w-]+-switch(?![\w-])/.test(text)).map(([path]) => path)).toEqual([]);
});
