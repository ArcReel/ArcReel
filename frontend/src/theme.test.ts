import { expect, it, vi } from "vitest";

import { getThemePreference, initTheme, setThemePreference } from "./theme";

it("disables transitions only while committing a changed palette", () => {
  const root = document.documentElement;
  const previous = root.classList.contains("dark");
  const preference = localStorage.getItem("arcreel_theme");
  const computedStyle = window.getComputedStyle;
  const commits: boolean[] = [];
  const flush = vi.spyOn(window, "getComputedStyle").mockImplementation((element) => {
    expect(root.dataset.themeSwitching).toBe("1");
    commits.push(root.classList.contains("dark"));
    return computedStyle.call(window, element);
  });
  try {
    root.classList.remove("dark");
    setThemePreference("light");
    setThemePreference("dark");
    expect(root.dataset.themeSwitching).toBeUndefined();
    setThemePreference("dark");
    setThemePreference("light");
    expect(commits).toEqual([true, false]);
    expect(root.dataset.themeSwitching).toBeUndefined();
  } finally {
    flush.mockRestore();
    root.classList.toggle("dark", previous);
    if (preference === null) localStorage.removeItem("arcreel_theme");
    else localStorage.setItem("arcreel_theme", preference);
  }
});

it("uses system defaults when storage is blocked and applies preferences when writes fail", () => {
  const root = document.documentElement;
  const previous = root.classList.contains("dark");
  const stored = localStorage.getItem("arcreel_theme");
  const blocked = vi.spyOn(window, "localStorage", "get").mockImplementation(() => {
    throw new DOMException("blocked", "SecurityError");
  });
  try {
    initTheme();
    expect(getThemePreference()).toBe("system");
    blocked.mockRestore();
    localStorage.setItem("arcreel_theme", "light");
    const quota = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    setThemePreference("dark");
    expect(getThemePreference()).toBe("dark");
    expect(root).toHaveClass("dark");
    quota.mockRestore();
    window.dispatchEvent(new StorageEvent("storage", { key: "arcreel_theme" }));
    expect(getThemePreference()).toBe("light");
    expect(root).not.toHaveClass("dark");
  } finally {
    vi.restoreAllMocks();
    root.classList.toggle("dark", previous);
    if (stored === null) localStorage.removeItem("arcreel_theme");
    else localStorage.setItem("arcreel_theme", stored);
  }
});
