import { defineRegionScenarios } from "../support/scenarios.ts";
import { expect } from "../support/test.ts";

const unseen = { "GET /api/v1/onboarding/status": { status: 200, body: { seen: false } } };

defineRegionScenarios("首次使用", [
  {
    name: "从默认入口进入大厅，键盘可在引导中前进与返回",
    path: "/",
    api: unseen,
    a11y: "all-viewports",
    viewports: "both",
    ready: async (page) => {
      await expect(page.getByRole("dialog", { name: "欢迎使用 ArcReel" })).toBeVisible();
      await expect(page).toHaveURL("/app/studio");
    },
    act: async (page) => {
      const settings = page.getByTitle("全局设置");
      await settings.focus();
      await expect(settings).not.toBeFocused();
      await page.getByRole("button", { name: "下一步" }).press("Enter");
      await expect(page.getByRole("dialog", { name: "新建项目" })).toContainText("从备份导入");
      await page.getByRole("button", { name: "上一步" }).press("Enter");
      await expect(page.getByRole("button", { name: "跳过" })).toBeVisible();
    },
  },
]);
