import type { TFunction } from "i18next";
import type { DriveStep, InteractionHook } from "driver.js";
import type { OnboardingProgress, OnboardingStep } from "@/types";
import { resolveAnchor, type MilestonePlan } from "./milestones";

const anchor = (name: string) => `[data-onboarding="${name}"]`;

function locate(anchors: readonly string[]) {
  return () => resolveAnchor(anchors) ?? document.body;
}

const clickedLink = (event: Event) => !!(event.target as Element | null)?.closest("a[href]");

function nudgeOutside(message: string): InteractionHook {
  return (_element, _step, { region, driver }) => {
    if (region === "outside") driver.nudge(message);
  };
}

/** 每段迷你引导 2 至 3 步，由真实操作推进；目标控件迟迟不出现时停在当前步，不会悬空。 */
export function milestoneSteps(
  step: OnboardingStep,
  plan: MilestonePlan,
  progress: OnboardingProgress | null,
  t: TFunction<"onboarding">,
): DriveStep[] {
  const first = locate(plan.anchors);
  switch (step) {
    case "provider":
      return [
        {
          element: first,
          popover: {
            title: t("tour_provider_pick_title"),
            description: t("tour_provider_pick_body"),
            instruction: t("tour_provider_pick_instruction"),
            showButtons: ["close"],
          },
          advanceOn: { event: "click", when: (_element, _step, { event }) => clickedLink(event) },
          onInteraction: nudgeOutside(t("tour_provider_pick_instruction")),
        },
        {
          element: anchor("provider-detail"),
          waitForElement: 8_000,
          onElementMissing: "stay",
          popover: { title: t("tour_provider_key_title"), description: t("tour_provider_key_body") },
          allowPageInteraction: true,
        },
      ];
    case "agent":
      return [
        {
          element: first,
          popover: { title: t("tour_agent_title"), description: t("tour_agent_body") },
          allowPageInteraction: true,
        },
        {
          element: anchor("agent-direct"),
          skipMissingElement: true,
          popover: { title: t("tour_agent_direct_title"), description: t("tour_agent_direct_body") },
          allowPageInteraction: true,
        },
      ];
    case "project":
      return [
        {
          element: anchor("sample-project"),
          skipMissingElement: true,
          popover: { title: t("tour_sample_title"), description: t("tour_sample_body") },
          allowPageInteraction: true,
        },
        progress?.has_project
          ? {
              element: first,
              popover: {
                title: t("tour_project_open_title"),
                description: t("tour_project_open_body"),
                instruction: t("tour_project_open_instruction"),
                showButtons: ["close"],
              },
              advanceOn: "click",
              onInteraction: nudgeOutside(t("tour_project_open_instruction")),
            }
          : {
              element: first,
              popover: {
                title: t("tour_project_new_title"),
                description: t("tour_project_new_body"),
                instruction: t("tour_project_new_instruction"),
                showButtons: ["close"],
              },
              advanceOn: "click",
              onInteraction: nudgeOutside(t("tour_project_new_instruction")),
            },
      ];
  }
}
