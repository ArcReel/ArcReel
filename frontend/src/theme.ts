import { safeLocalStorageGet, safeLocalStorageSet } from "@/utils/storage";
import { getDesktopHost } from "@/desktop/host";
import { useSyncExternalStore } from "react";

/**
 * 主题偏好：本机偏好，不经后端保存。深色由 <html> 上的 .dark 类决定。
 * index.html 的内联脚本在首屏渲染前按同一个存储键和同一套规则加上 .dark，避免先闪一下错误的主题；改这里时一起改。
 */
export const THEME_PREFERENCES = ["light", "dark", "system"] as const;
export type ThemePreference = (typeof THEME_PREFERENCES)[number];

const STORAGE_KEY = "arcreel_theme";
const SYSTEM_DARK_QUERY = "(prefers-color-scheme: dark)";
let unsavedPreference: ThemePreference | null = null;
const listeners = new Set<() => void>();

export function isThemePreference(value: unknown): value is ThemePreference {
  return THEME_PREFERENCES.includes(value as ThemePreference);
}

export function getThemePreference(): ThemePreference {
  const stored = unsavedPreference ?? safeLocalStorageGet(STORAGE_KEY);
  return isThemePreference(stored) ? stored : "system";
}

function systemPrefersDark(): boolean {
  return typeof window.matchMedia !== "function" || window.matchMedia(SYSTEM_DARK_QUERY).matches;
}

function applyTheme(initial = false) {
  const preference = getThemePreference();
  const dark = preference === "dark" || (preference === "system" && systemPrefersDark());
  getDesktopHost()?.window.setTheme(preference, dark);
  const root = document.documentElement;
  if (root.classList.contains("dark") === dark) return;
  if (!initial) root.dataset.themeSwitching = "1";
  root.classList.toggle("dark", dark);
  if (!initial) {
    // Commit the new palette before restoring hover transitions.
    window.getComputedStyle(root).getPropertyValue("opacity");
    delete root.dataset.themeSwitching;
  }
}

function applyAndNotify() {
  applyTheme();
  for (const listener of listeners) listener();
}

export function setThemePreference(preference: ThemePreference) {
  unsavedPreference = safeLocalStorageSet(STORAGE_KEY, preference) ? null : preference;
  applyAndNotify();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useThemePreference(): ThemePreference {
  return useSyncExternalStore(subscribe, getThemePreference);
}

export function initTheme() {
  applyTheme(true);
  window.addEventListener("storage", (event) => {
    if (event.key === STORAGE_KEY || event.key === null) {
      unsavedPreference = null;
      applyAndNotify();
    }
  });
  if (typeof window.matchMedia === "function") {
    window.matchMedia(SYSTEM_DARK_QUERY).addEventListener("change", () => applyTheme());
  }
}
