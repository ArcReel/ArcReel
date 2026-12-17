import { expect, it, vi } from "vitest";

import { setThemePreference } from "./theme";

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
