import { ROUTE_APP_SETTINGS, ROUTE_APP_STUDIO, settingsSectionPath } from "@/app-routes";
import { studioProjectPath } from "@/components/studio/studio-location";
import type { OnboardingProgress, OnboardingStep } from "@/types";

export const MILESTONES: readonly OnboardingStep[] = ["provider", "agent", "project"];

export type MilestoneFacts = Record<OnboardingStep, boolean>;

export type OnboardingSurface = "lobby" | "settings" | "workbench";

export interface MilestonePlan {
  path: string;
  anchors: readonly string[];
}

const anchor = (name: string) => `[data-onboarding="${name}"]`;

export function milestoneFacts(
  availableMediaTypes: readonly string[],
  agentConfigured: boolean,
  progress: OnboardingProgress | null,
): MilestoneFacts {
  return {
    provider: availableMediaTypes.includes("image") || availableMediaTypes.includes("video"),
    agent: agentConfigured,
    project: progress?.first_creation ?? false,
  };
}

export function onboardingSurface(path: string): OnboardingSurface | null {
  const trimmed = path.replace(/\/+$/, "");
  if (trimmed === ROUTE_APP_STUDIO) return "lobby";
  if (trimmed === ROUTE_APP_SETTINGS) return "settings";
  if (trimmed.startsWith(`${ROUTE_APP_STUDIO}/`)) return "workbench";
  return null;
}

/** 每个里程碑先落到能完成它的真实页面，再把迷你引导挂到页面上已渲染的控件。 */
export function planMilestone(step: OnboardingStep, progress: OnboardingProgress | null): MilestonePlan {
  switch (step) {
    case "provider":
      return { path: settingsSectionPath("providers", { cap: "image" }), anchors: [anchor("provider-gallery")] };
    case "agent":
      return { path: settingsSectionPath("arcreel-agent"), anchors: [anchor("agent-direct"), anchor("agent-start"), anchor("agent-add")] };
    case "project":
      if (progress?.has_project && progress.first_project) {
        return {
          path: studioProjectPath(progress.first_project),
          anchors: ['[data-testid="studio-session-new"]', "[data-agent-composer]"],
        };
      }
      return {
        path: ROUTE_APP_STUDIO,
        anchors: progress?.has_project ? [anchor("project-entry"), anchor("new-project")] : [anchor("new-project")],
      };
  }
}

export function isAtPlan(plan: MilestonePlan, location: { pathname: string; search: string }): boolean {
  const target = new URL(plan.path, "http://local");
  const currentPath = location.pathname.replace(/\/+$/, "");
  if (target.pathname !== currentPath) {
    if (target.pathname.startsWith(`${ROUTE_APP_STUDIO}/`) && currentPath.startsWith(`${target.pathname}/`)) {
      return true;
    }
    return false;
  }
  const current = new URLSearchParams(location.search);
  return [...current.keys()].every((key) => target.searchParams.has(key)) &&
    [...target.searchParams].every(([key, value]) => current.get(key) === value);
}

export function resolveAnchor(anchors: readonly string[], root: ParentNode = document): HTMLElement | null {
  for (const selector of anchors) {
    const element = root.querySelector<HTMLElement>(selector);
    if (element) return element;
  }
  return null;
}

const BLOCKING_DIALOG = '[role="dialog"],[role="alertdialog"]';
const DRIVER_CONTAINER = ".driver-checklist, .driver-popover, .driver-layer";

/** Base UI 弹窗不是原生 dialog，引导层叠在上面会留下孤立遮罩，只要有可见业务弹窗就让引导让位。 */
export function hasBlockingDialog(root: ParentNode = document): boolean {
  return [...root.querySelectorAll(BLOCKING_DIALOG)].some((element) => (
    !element.closest(DRIVER_CONTAINER)
    && !element.hasAttribute("hidden")
    && element.getAttribute("aria-hidden") !== "true"
  ));
}

export function waitForAnchor(
  anchors: readonly string[],
  { signal, timeout = 10_000 }: { signal: AbortSignal; timeout?: number },
): Promise<HTMLElement | null> {
  const found = resolveAnchor(anchors);
  if (found) return Promise.resolve(found);
  return new Promise((resolve) => {
    const finish = (element: HTMLElement | null) => {
      observer.disconnect();
      clearTimeout(timer);
      signal.removeEventListener("abort", abort);
      resolve(element);
    };
    const abort = () => finish(null);
    const observer = new MutationObserver(() => {
      const element = resolveAnchor(anchors);
      if (element) finish(element);
    });
    const timer = setTimeout(() => finish(null), timeout);
    signal.addEventListener("abort", abort);
    observer.observe(document.body, { childList: true, subtree: true });
  });
}
