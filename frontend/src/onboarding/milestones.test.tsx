import { afterEach, expect, it } from "vitest";
import { hasBlockingDialog, isAtPlan, onboardingSurface, planMilestone } from "./milestones";

afterEach(() => {
  document.body.innerHTML = "";
});

it("每个里程碑先落到能完成它的真实页面，已有项目时直达工作台而不是再新建", () => {
  expect(planMilestone("provider", null)).toEqual({
    path: "/app/settings?section=providers&cap=image", anchors: ['[data-onboarding="provider-gallery"]'],
  });
  expect(planMilestone("agent", null).path).toBe("/app/settings?section=arcreel-agent");
  expect(planMilestone("project", null).anchors).toEqual(['[data-onboarding="new-project"]']);
  expect(planMilestone("project", { sample_project: null, first_project: "mine", has_project: true, first_creation: false }))
    .toEqual({ path: "/app/studio/mine", anchors: ['[data-testid="studio-session-new"]', "[data-agent-composer]"] });
  expect(planMilestone("project", { sample_project: null, first_project: null, has_project: true, first_creation: false }).anchors[0])
    .toBe('[data-onboarding="project-entry"]');
});

it("同一设置页带了额外参数时仍视为不在目标位置，需要先回到入口页", () => {
  const plan = planMilestone("provider", null);
  expect(isAtPlan(plan, { pathname: "/app/settings", search: "?section=providers&cap=image" })).toBe(true);
  expect(isAtPlan(plan, { pathname: "/app/settings", search: "?section=providers&cap=image&provider=gemini" })).toBe(false);
  expect(isAtPlan(plan, { pathname: "/app/studio", search: "" })).toBe(false);
  const projectPlan = planMilestone("project", { sample_project: null, first_project: "mine", has_project: true, first_creation: false });
  expect(isAtPlan(projectPlan, { pathname: "/app/studio/mine/episodes/1/script", search: "" })).toBe(true);
  expect(onboardingSurface("/app/studio/")).toBe("lobby");
  expect(onboardingSurface("/app/studio/demo/episodes/1/script")).toBe("workbench");
  expect(onboardingSurface("/login")).toBeNull();
});

it("业务弹窗打开时让位，隐藏弹窗和清单面板自身的 dialog 角色不算", () => {
  document.body.innerHTML = '<div class="driver-checklist"><div role="dialog"></div></div><div role="dialog" hidden></div><div role="dialog" aria-hidden="true"></div>';
  expect(hasBlockingDialog()).toBe(false);
  document.body.insertAdjacentHTML("beforeend", '<div role="alertdialog"></div>');
  expect(hasBlockingDialog()).toBe(true);
});
