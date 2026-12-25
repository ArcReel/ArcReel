import "driver.js/dist/driver.css";
import "driver.js/dist/checklist.css";
import "./onboarding.css";

import { useCallback, useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import { useLocation, useSearch } from "wouter";
import { driver, type Config, type Driver } from "driver.js";
import { checklist, type Checklist, type ChecklistEvent } from "driver.js/checklist";
import { useAssistantStore } from "@/stores/assistant-store";
import { useAuthStore } from "@/stores/auth-store";
import { useConfigStatusStore } from "@/stores/config-status-store";
import { useOnboardingStore } from "@/stores/onboarding-store";
import { useProjectsStore } from "@/stores/projects-store";
import { useTasksStore } from "@/stores/tasks-store";
import type { OnboardingStep } from "@/types";
import { safeSessionStorageGet, safeSessionStorageSet } from "@/utils/storage";
import {
  MILESTONES,
  hasBlockingDialog,
  isAtPlan,
  milestoneFacts,
  onboardingSurface,
  planMilestone,
  waitForAnchor,
  type MilestoneFacts,
  type OnboardingSurface,
} from "./milestones";
import { parseStudioLocation } from "@/components/studio/studio-location";
import { hasSampleTourPending, takeSampleTourPending } from "./fresh-project";
import { customProviderSteps, milestoneSteps, sampleWorkbenchSteps } from "./tours";

const AUTO_OPENED_KEY = "arcreel:onboarding-opened";

export function OnboardingTour() {
  const [path] = useLocation();
  const authenticated = useAuthStore((s) => s.isAuthenticated);
  const surface = authenticated ? onboardingSurface(path) : null;
  const seen = useOnboardingStore((s) => s.seen);
  const active = useOnboardingStore((s) => s.active);
  const loadStatus = useOnboardingStore((s) => s.loadStatus);
  useEffect(() => {
    if (!authenticated || seen !== null) return;
    const controller = new AbortController();
    void loadStatus({ signal: controller.signal });
    return () => controller.abort();
  }, [authenticated, loadStatus, seen]);

  // 清单只是右下角的非阻塞入口；已看过（含实机测试预置的已看过）时不自动出现。
  return surface && (active || seen === false) ? <OnboardingChecklist surface={surface} /> : null;
}

function currentFacts(): MilestoneFacts {
  const config = useConfigStatusStore.getState();
  return milestoneFacts(config.availableMediaTypes, config.isEmbeddedAgentConfigured, useOnboardingStore.getState().progress);
}

function reducedMotion() {
  return document.documentElement.dataset.sgMotion === "reduce";
}

function tourConfig(t: TFunction<"onboarding">, options?: { animate?: boolean; showProgress?: boolean }): Config {
  const animate = (options?.animate ?? true) && !reducedMotion();
  return {
    animate,
    smoothScroll: animate,
    popoverClass: "sg-onboarding-popover",
    overlayOpacity: 0.52,
    stagePadding: 8,
    stageRadius: 12,
    showProgress: options?.showProgress ?? true,
    progressText: t("tour_progress", { current: "{{current}}", total: "{{total}}" }),
    nextBtnText: t("next"),
    prevBtnText: t("prev"),
    doneBtnText: t("done"),
    closeBtnLabel: t("tour_close"),
    overlayClickBehavior: "none",
  };
}

function OnboardingChecklist({ surface }: { surface: OnboardingSurface }) {
  const { t, i18n } = useTranslation("onboarding");
  const [path, navigate] = useLocation();
  const search = useSearch();
  const language = i18n.resolvedLanguage ?? i18n.language;
  const media = useConfigStatusStore((s) => s.availableMediaTypes);
  const agentReady = useConfigStatusStore((s) => s.isEmbeddedAgentConfigured);
  const progress = useOnboardingStore((s) => s.progress);
  const replay = useOnboardingStore((s) => s.replay);
  const openCount = useOnboardingStore((s) => s.openCount);
  const facts = milestoneFacts(media, agentReady, progress);

  const tRef = useRef(t);
  const navigateRef = useRef(navigate);
  const hereRef = useRef({ pathname: path, search, surface });
  useEffect(() => {
    tRef.current = t;
    navigateRef.current = navigate;
    hereRef.current = { pathname: path, search, surface };
  });
  const listRef = useRef<Checklist | null>(null);
  const tourRef = useRef<{
    step: OnboardingStep;
    scope: { kind: "settings"; section: string; custom?: boolean } | { kind: "lobby" } | { kind: "project"; project: string };
    driver: Driver;
  } | null>(null);
  const runRef = useRef<AbortController | null>(null);
  const suppressedRef = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    void useOnboardingStore.getState().refreshProgress({ signal: controller.signal });
    return () => controller.abort();
  }, [path]);

  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === "visible") void useOnboardingStore.getState().refreshProgress();
    };
    document.addEventListener("visibilitychange", refresh);
    return () => document.removeEventListener("visibilitychange", refresh);
  }, []);

  // 同页提交首镜生成、发起 Agent 对话或新建项目时，立即刷新服务端里程碑事实，不依赖切页。
  useEffect(() => {
    let lastTasks = useTasksStore.getState().rowsById.size;
    let lastSessions = useAssistantStore.getState().sessions.length;
    let lastProjects = useProjectsStore.getState().projects.length;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const schedule = () => {
      if (useOnboardingStore.getState().progress?.first_creation) return;
      if (timer !== null) return;
      timer = setTimeout(() => {
        timer = null;
        void useOnboardingStore.getState().refreshProgress();
      }, 250);
    };
    const unsubs = [
      useTasksStore.subscribe((state) => {
        if (state.rowsById.size !== lastTasks) {
          lastTasks = state.rowsById.size;
          schedule();
        }
      }),
      useAssistantStore.subscribe((state) => {
        if (state.sessions.length !== lastSessions) {
          lastSessions = state.sessions.length;
          schedule();
        }
      }),
      useProjectsStore.subscribe((state) => {
        if (state.projects.length !== lastProjects) {
          lastProjects = state.projects.length;
          schedule();
        }
      }),
    ];
    return () => {
      if (timer !== null) clearTimeout(timer);
      unsubs.forEach((stop) => stop());
    };
  }, []);

  const run = useCallback(async (step: OnboardingStep) => {
    runRef.current?.abort();
    tourRef.current?.driver.destroy();
    const controller = new AbortController();
    runRef.current = controller;
    listRef.current?.close();
    const latestProgress = useOnboardingStore.getState().progress;
    const plan = planMilestone(step, latestProgress);
    if (!isAtPlan(plan, hereRef.current)) navigateRef.current(plan.path);
    const element = await waitForAnchor(plan.anchors, { signal: controller.signal });
    if (controller.signal.aborted) return;
    if (!element || hasBlockingDialog()) {
      if (hereRef.current.surface !== "workbench") listRef.current?.open();
      return;
    }
    const steps = milestoneSteps(step, plan, latestProgress, tRef.current);
    const tour = driver({
      ...tourConfig(tRef.current, { animate: step !== "provider", showProgress: steps.length > 1 }),
      steps,
      onDestroyed: () => {
        if (tourRef.current?.driver === tour) tourRef.current = null;
        listRef.current?.refresh();
      },
    });
    const scope = step === "provider"
      ? { kind: "settings" as const, section: "providers" }
      : step === "agent"
        ? { kind: "settings" as const, section: "arcreel-agent" }
        : latestProgress?.has_project && latestProgress.first_project
          ? { kind: "project" as const, project: latestProgress.first_project }
          : { kind: "lobby" as const };
    tourRef.current = { step, scope, driver: tour };
    tour.drive();
  }, []);

  useEffect(() => {
    const t = tRef.current;
    const store = useOnboardingStore.getState();
    const onEvent = (event: ChecklistEvent) => {
      const step = MILESTONES.find((id) => id === event.itemId);
      if (event.type === "item_started" && step) store.track({ event: "step_started", step });
      if (event.type === "item_completed" && step) store.track({ event: "step_completed", step });
      if (event.type === "completed") store.complete();
    };
    const list = checklist({
      id: "arcreel-first-run",
      title: t("checklist_title"),
      description: t("checklist_desc"),
      launcherText: t("checklist_launcher"),
      completeTitle: t("checklist_complete_title"),
      completeDescription: t("checklist_complete_desc"),
      completeLauncherText: t("checklist_complete_launcher"),
      progressText: t("checklist_progress", { done: "{{done}}", total: "{{total}}" }),
      position: "bottom-right",
      offset: { x: 16, y: 16 },
      className: "sg-onboarding-checklist",
      items: MILESTONES.map((id) => ({
        id,
        title: t(`step_${id}_title`),
        description: t(`step_${id}_desc`),
        action: () => void run(id),
        completeWhen: () => currentFacts()[id],
      })),
      onEvent,
    });
    listRef.current = list;

    const dismiss = () => {
      const latest = currentFacts();
      const done = MILESTONES.every((id) => latest[id]);
      useOnboardingStore.getState().exit(done ? "completed" : "skipped");
    };
    const show = () => {
      list.show();
      const root = document.querySelector(".sg-onboarding-checklist");
      root?.classList.toggle("sg-onboarding-workbench", hereRef.current.surface === "workbench");
      const panel = document.querySelector(".sg-onboarding-checklist .driver-checklist-panel");
      if (!panel || panel.querySelector(".sg-onboarding-dismiss")) return;
      const footer = document.createElement("div");
      footer.className = "sg-onboarding-footer";
      const button = document.createElement("button");
      button.type = "button";
      button.className = "sg-onboarding-dismiss";
      button.textContent = t("checklist_dismiss");
      button.addEventListener("click", dismiss);
      footer.appendChild(button);
      panel.appendChild(footer);
    };

    let frame = 0;
    const sync = () => {
      frame = 0;
      const blocked = hasBlockingDialog();
      if (blocked === suppressedRef.current) return;
      suppressedRef.current = blocked;
      if (blocked) {
        runRef.current?.abort();
        tourRef.current?.driver.destroy();
        list.hide();
      } else {
        show();
      }
    };
    const observer = new MutationObserver(() => {
      frame ||= requestAnimationFrame(sync);
    });
    observer.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ["role", "hidden", "aria-hidden", "data-open"],
    });
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && hasBlockingDialog()) {
        runRef.current?.abort();
        tourRef.current?.driver.destroy();
      }
    };
    window.addEventListener("keydown", onKeyDown, true);

    suppressedRef.current = hasBlockingDialog();
    if (!suppressedRef.current) show();
    if (useOnboardingStore.getState().seen === false && !useOnboardingStore.getState().active) {
      store.track({ event: "exposed" });
    }
    const initial = currentFacts();
    const allDone = MILESTONES.every((id) => initial[id]);
    if (!suppressedRef.current && hereRef.current.surface === "lobby" && !allDone && !safeSessionStorageGet(AUTO_OPENED_KEY)) {
      safeSessionStorageSet(AUTO_OPENED_KEY, "1");
      list.open();
    }

    return () => {
      window.removeEventListener("keydown", onKeyDown, true);
      observer.disconnect();
      cancelAnimationFrame(frame);
      runRef.current?.abort();
      tourRef.current?.driver.destroy();
      list.hide();
      listRef.current = null;
    };
  }, [language, run]);

  const factsKey = MILESTONES.map((id) => (facts[id] ? id : "")).join("|");
  useEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const latest = currentFacts();
    for (const id of MILESTONES) {
      if (!latest[id] && list.getProgress().completed.includes(id)) list.uncomplete(id);
    }
    list.refresh();
    const tour = tourRef.current;
    if (tour && latest[tour.step] && tour.driver.isActive()) {
      const t = tRef.current;
      tour.driver.updatePopover({ title: t(`tour_${tour.step}_ready_title`), description: t(`tour_${tour.step}_ready_body`) });
    }
  }, [factsKey]);

  useEffect(() => {
    const root = document.querySelector(".sg-onboarding-checklist");
    root?.classList.toggle("sg-onboarding-workbench", surface === "workbench");
    if (surface === "workbench") listRef.current?.close();
    const params = new URLSearchParams(search);
    const location = parseStudioLocation(path, search);
    const activeTour = tourRef.current;
    if (activeTour) {
      const { scope } = activeTour;
      if (scope.kind === "settings") {
        const currentSection = params.get("section") ?? "providers";
        if (surface !== "settings" || currentSection !== scope.section) {
          activeTour.driver.destroy();
        } else if (scope.section === "providers" && !scope.custom && params.get("custom") === "new") {
          // 用户按引导点进了「+ 自定义供应商」：平滑切到表单内 2 步实操引导，而不是直接中断丢下用户。
          activeTour.driver.destroy();
          runRef.current?.abort();
          const controller = new AbortController();
          runRef.current = controller;
          void waitForAnchor(['[data-onboarding="custom-provider-connect"]'], { signal: controller.signal }).then((el) => {
            if (controller.signal.aborted || !el || hasBlockingDialog()) return;
            const steps = customProviderSteps(tRef.current);
            const tour = driver({
              ...tourConfig(tRef.current, { animate: false, showProgress: steps.length > 1 }),
              steps,
              onDestroyed: () => {
                if (tourRef.current?.driver === tour) tourRef.current = null;
                listRef.current?.refresh();
              },
            });
            tourRef.current = { step: "provider", scope: { kind: "settings", section: "providers", custom: true }, driver: tour };
            tour.drive();
          });
          return () => controller.abort();
        } else if (scope.section === "providers" && Boolean(scope.custom) !== params.has("custom")) {
          activeTour.driver.destroy();
        }
      } else if (scope.kind === "lobby" && surface !== "lobby") {
        activeTour.driver.destroy();
      } else if (scope.kind === "project" && (!location || location.project !== scope.project)) {
        activeTour.driver.destroy();
      }
    }
    if (!location || location.view !== "workbench" || location.episode === null || !hasSampleTourPending(location.project)) return;
    runRef.current?.abort();
    tourRef.current?.driver.destroy();
    const controller = new AbortController();
    runRef.current = controller;
    void waitForAnchor(['[data-onboarding="studio-stages"]'], { signal: controller.signal }).then((anchor) => {
      if (controller.signal.aborted || !anchor || hasBlockingDialog()) return;
      if (!takeSampleTourPending(location.project)) return;
      const steps = sampleWorkbenchSteps(tRef.current);
      const tour = driver({
        ...tourConfig(tRef.current, { showProgress: steps.length > 1 }),
        steps,
        onDestroyed: () => {
          if (tourRef.current?.driver === tour) tourRef.current = null;
          listRef.current?.refresh();
        },
      });
      tourRef.current = { step: "project", scope: { kind: "project", project: location.project }, driver: tour };
      tour.drive();
    });
    return () => controller.abort();
  }, [path, search, surface]);

  useEffect(() => {
    if ((replay > 0 || openCount > 0) && !suppressedRef.current) listRef.current?.open();
  }, [replay, openCount]);

  return null;
}
