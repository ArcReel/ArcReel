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

const destroyOnMissing = (_el: Element | undefined, _step: DriveStep, { driver }: { driver: { destroy: () => void } }) => {
  driver.destroy();
  return false as const;
};

/** 每段迷你引导 2 至 3 步，由真实操作推进；目标控件已卸载或进入自定义表单时干净退出，不会回退到 document.body。 */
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
          element: anchor("provider-filters"),
          skipMissingElement: true,
          popover: {
            title: t("tour_provider_toolbar_title"),
            description: t("tour_provider_toolbar_body"),
            showButtons: ["next", "close"],
            side: "bottom",
            align: "start",
          },
          allowPageInteraction: true,
        },
        {
          element: anchor("provider-add-custom"),
          skipMissingElement: true,
          popover: {
            title: t("tour_provider_custom_title"),
            description: t("tour_provider_custom_body"),
            side: "bottom",
            align: "end",
          },
          allowPageInteraction: true,
        },
        {
          element: anchor("provider-gallery"),
          onElementMissing: destroyOnMissing,
          popover: {
            title: t("tour_provider_pick_title"),
            description: t("tour_provider_pick_body"),
            instruction: t("tour_provider_pick_instruction"),
            showButtons: ["previous", "close"],
            side: "top",
            align: "start",
          },
          advanceOn: { event: "click", when: (_element, _step, { event }) => clickedLink(event) },
          onInteraction: nudgeOutside(t("tour_provider_pick_instruction")),
        },
        {
          element: anchor("provider-key-card"),
          waitForElement: 8_000,
          onElementMissing: destroyOnMissing,
          popover: {
            title: t("tour_provider_key_title"),
            description: t("tour_provider_key_body"),
            showButtons: ["next", "close"],
            side: "bottom",
            align: "start",
          },
          allowPageInteraction: true,
        },
      ];
    case "agent":
      return [
        {
          element: first,
          popover: {
            title: t("tour_agent_direct_title"),
            description: t("tour_agent_direct_body"),
            showButtons: ["next", "close"],
            side: "bottom",
            align: "start",
          },
          allowPageInteraction: true,
        },
        {
          element: anchor("agent-start"),
          skipMissingElement: true,
          popover: {
            title: t("tour_agent_title"),
            description: t("tour_agent_body"),
            side: "bottom",
            align: "start",
          },
          allowPageInteraction: true,
        },
      ];
    case "project": {
      if (progress?.has_project && progress.first_project) {
        return [
          {
            element: first,
            popover: {
              title: t("tour_workbench_agent_title"),
              description: t("tour_workbench_agent_body"),
              instruction: t("tour_workbench_agent_instruction"),
              showButtons: ["close"],
              side: "right",
              align: "center",
            },
            advanceOn: "click",
            onInteraction: nudgeOutside(t("tour_workbench_agent_instruction")),
          },
        ];
      }
      const hasSampleButton = !progress?.sample_project && Boolean(resolveAnchor([anchor("sample-project")]));
      const steps: DriveStep[] = [];
      if (hasSampleButton) {
        steps.push({
          element: anchor("sample-project"),
          skipMissingElement: true,
          popover: {
            title: t("tour_sample_title"),
            description: t("tour_sample_body"),
            showButtons: ["next", "close"],
            side: "bottom",
            align: "center",
          },
          allowPageInteraction: true,
        });
      }
      steps.push(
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
                showButtons: hasSampleButton ? ["previous", "close"] : ["close"],
                side: "bottom",
                align: "center",
              },
              advanceOn: "click",
              onInteraction: nudgeOutside(t("tour_project_new_instruction")),
            },
      );
      return steps;
    }
  }
}

/** 自定义供应商表单内 2 步实操引导：连接地址与密钥 -> 同步模型与保存。 */
export function customProviderSteps(t: TFunction<"onboarding">): DriveStep[] {
  return [
    {
      element: anchor("custom-provider-connect"),
      onElementMissing: destroyOnMissing,
      popover: {
        title: t("tour_custom_connect_title"),
        description: t("tour_custom_connect_body"),
        showButtons: ["next", "close"],
        side: "bottom",
        align: "start",
      },
      allowPageInteraction: true,
    },
    {
      element: anchor("custom-provider-models"),
      skipMissingElement: true,
      popover: {
        title: t("tour_custom_models_title"),
        description: t("tour_custom_models_body"),
        side: "top",
        align: "start",
      },
      allowPageInteraction: true,
    },
  ];
}

/** 示例项目工作台 5 步互动导览：真正带创作者点开项目资产看设定图、回到分集预览分镜与剪辑，并认识 Agent 入口。 */
export function sampleWorkbenchSteps(t: TFunction<"onboarding">): DriveStep[] {
  return [
    {
      element: anchor("studio-stages"),
      popover: {
        title: t("tour_wb_stages_title"),
        description: t("tour_wb_stages_body"),
        showButtons: ["next", "close"],
        side: "bottom",
        align: "center",
      },
      allowPageInteraction: true,
    },
    {
      element: '[data-stage="assets"]',
      skipMissingElement: true,
      popover: {
        title: t("tour_wb_assets_title"),
        description: t("tour_wb_assets_body"),
        instruction: t("tour_wb_assets_instruction"),
        showButtons: ["previous", "close"],
        side: "right",
        align: "center",
      },
      advanceOn: "click",
      onInteraction: nudgeOutside(t("tour_wb_assets_instruction")),
    },
    {
      element: '[data-testid="studio-episode-list"] button',
      waitForElement: 5_000,
      onElementMissing: destroyOnMissing,
      popover: {
        title: t("tour_wb_back_episode_title"),
        description: t("tour_wb_back_episode_body"),
        instruction: t("tour_wb_back_episode_instruction"),
        showButtons: ["close"],
        side: "right",
        align: "center",
      },
      advanceOn: "click",
      onInteraction: nudgeOutside(t("tour_wb_back_episode_instruction")),
    },
    {
      element: anchor("studio-stages"),
      waitForElement: 5_000,
      onElementMissing: destroyOnMissing,
      popover: {
        title: t("tour_wb_preview_title"),
        description: t("tour_wb_preview_body"),
        showButtons: ["next", "close"],
        side: "bottom",
        align: "center",
      },
      allowPageInteraction: true,
    },
    {
      element: '[data-testid="studio-sessions"]',
      skipMissingElement: true,
      popover: {
        title: t("tour_wb_agent_title"),
        description: t("tour_wb_agent_body"),
        side: "right",
        align: "end",
      },
      allowPageInteraction: true,
    },
  ];
}
