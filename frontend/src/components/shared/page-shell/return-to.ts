import { useCallback, useEffect } from "react";
import { useLocation, useSearch } from "wouter";

import {
  ROUTE_APP,
  ROUTE_APP_ASSETS,
  ROUTE_APP_PROJECTS,
  ROUTE_APP_SETTINGS,
  WORKSPACE_ROUTE_FILES,
  WORKSPACE_ROUTE_SETTINGS,
  projectWorkspacePath,
} from "@/app-routes";
import { DEMO_PROJECT_NAME } from "@/onboarding/demo-project";

const RETURN_TO_KEY = "arcreel:returnTo";
const WORKSPACE_RETURN_TO_KEY = "arcreel:workspaceReturnTo";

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
    sessionStorage.setItem(RETURN_TO_KEY, target);
    if (workspaceProject(location) !== null) sessionStorage.setItem(WORKSPACE_RETURN_TO_KEY, target);
  }, [location, search]);
}

export function useReturnTo() {
  const [, navigate] = useLocation();
  return useCallback(() => {
    const target = sessionStorage.getItem(RETURN_TO_KEY);
    navigate(target && isAppPath(target) ? target : ROUTE_APP_PROJECTS);
  }, [navigate]);
}

export function useProjectSettingsReturn(projectName: string) {
  const [, navigate] = useLocation();
  return useCallback(() => {
    const target = sessionStorage.getItem(WORKSPACE_RETURN_TO_KEY);
    const sameProject = target !== null && workspaceProject(target) === projectName;
    navigate(sameProject ? target : projectWorkspacePath(projectName));
  }, [navigate, projectName]);
}
