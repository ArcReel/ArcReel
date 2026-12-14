import { useCallback, useEffect } from "react";
import { useLocation, useSearch } from "wouter";

import {
  ROUTE_APP,
  ROUTE_APP_ASSETS,
  ROUTE_APP_PROJECTS,
  ROUTE_APP_SETTINGS,
  ROUTE_APP_STUDIO,
  WORKSPACE_ROUTE_FILES,
  WORKSPACE_ROUTE_SETTINGS,
  projectWorkspacePath,
} from "@/app-routes";
import { DEMO_PROJECT_NAME } from "@/onboarding/demo-project";
import { safeSessionStorageGet, safeSessionStorageRemove, safeSessionStorageSet } from "@/utils/storage";

const RETURN_TO_KEY = "arcreel:returnTo";
const WORKSPACE_RETURN_TO_KEY = "arcreel:workspaceReturnTo";

// 写入失败时只在当前页面保留来源，并清掉上一次的地址，避免刷新后跳回另一项目。
let unsavedReturnTo: string | null = null;
let unsavedWorkspaceReturnTo: string | null = null;

function rememberReturnTo(key: string, target: string): string | null {
  if (safeSessionStorageSet(key, target)) return null;
  safeSessionStorageRemove(key);
  return target;
}

function readReturnTo() {
  return unsavedReturnTo ?? safeSessionStorageGet(RETURN_TO_KEY);
}

const RETURN_TO_PAGES = [ROUTE_APP_SETTINGS, ROUTE_APP_ASSETS];

const REDIRECT_ONLY_PATHS = [`${ROUTE_APP_PROJECTS}/${DEMO_PROJECT_NAME}/${WORKSPACE_ROUTE_SETTINGS}`];

function isAppPath(path: string) {
  return path.startsWith(`${ROUTE_APP}/`);
}

const PROJECT_PATH = new RegExp(`^${ROUTE_APP_PROJECTS}/([^/]+)(/[^/]+)?`, "i");

function normalizePath(path: string) {
  return path.toLowerCase().replace(/\/+$/, "");
}

function isLegacyRedirect(path: string) {
  return PROJECT_PATH.exec(normalizePath(path))?.[2] === `/${WORKSPACE_ROUTE_FILES}`;
}

function isReturnTarget(path: string) {
  const normalized = normalizePath(path);
  if (REDIRECT_ONLY_PATHS.includes(normalized) || isLegacyRedirect(path)) return false;
  return !RETURN_TO_PAGES.some((page) => normalized === page || normalized.startsWith(`${page}/`));
}

function workspaceProject(path: string): string | null {
  const pathname = path.split("?", 1)[0].replace(/\/+$/, "");
  const match = PROJECT_PATH.exec(pathname);
  const section = match?.[2]?.toLowerCase();
  if (!match || section === `/${WORKSPACE_ROUTE_SETTINGS}` || section === `/${WORKSPACE_ROUTE_FILES}`) return null;
  try {
    return decodeURIComponent(match[1]);
  } catch {
    return null;
  }
}

export function useTrackReturnTo() {
  const [location] = useLocation();
  const search = useSearch();
  useEffect(() => {
    if (!isAppPath(location) || !isReturnTarget(location)) return;
    const target = search ? `${location}?${search}` : location;
    unsavedReturnTo = rememberReturnTo(RETURN_TO_KEY, target);
    if (workspaceProject(location) !== null) {
      unsavedWorkspaceReturnTo = rememberReturnTo(WORKSPACE_RETURN_TO_KEY, target);
    }
  }, [location, search]);
}

export function useReturnTo() {
  const [, navigate] = useLocation();
  return useCallback(() => {
    const target = readReturnTo();
    navigate(target && isAppPath(target) ? target : ROUTE_APP_PROJECTS);
  }, [navigate]);
}

export function useProjectSettingsReturn(projectName: string) {
  const [, navigate] = useLocation();
  return useCallback(() => {
    const target = unsavedWorkspaceReturnTo ?? safeSessionStorageGet(WORKSPACE_RETURN_TO_KEY);
    const sameProject = target !== null && workspaceProject(target) === projectName;
    navigate(sameProject ? target : projectWorkspacePath(projectName));
  }, [navigate, projectName]);
}

/**
 * 全局设置的返回来源：进入前最后停留的应用地址。来自项目（新旧工作台或项目设置）时带项目名，
 * 由调用方核对项目是否仍在；项目已删或改了目录名时退回同一外壳的大厅。没有记录时退回旧大厅，默认入口切换后改为新大厅。
 */
export type SettingsReturnSource =
  | { kind: "project"; project: string; target: string; lobby: string }
  | { kind: "lobby"; target: string }
  | { kind: "other"; target: string };

const SOURCE_PROJECT_PATH = new RegExp(`^(${ROUTE_APP_PROJECTS}|${ROUTE_APP_STUDIO})/([^/]+)`, "i");

export function readSettingsReturnSource(): SettingsReturnSource {
  const target = readReturnTo();
  if (!target || !isAppPath(target)) return { kind: "lobby", target: ROUTE_APP_PROJECTS };
  const pathname = normalizePath(target.split("?", 1)[0]);
  if (pathname === ROUTE_APP_PROJECTS || pathname === ROUTE_APP_STUDIO) return { kind: "lobby", target };
  const match = SOURCE_PROJECT_PATH.exec(target.split("?", 1)[0]);
  if (match) {
    try {
      const lobby = match[1].toLowerCase() === ROUTE_APP_STUDIO ? ROUTE_APP_STUDIO : ROUTE_APP_PROJECTS;
      return { kind: "project", project: decodeURIComponent(match[2]), target, lobby };
    } catch {
      return { kind: "lobby", target: ROUTE_APP_PROJECTS };
    }
  }
  return { kind: "other", target };
}
