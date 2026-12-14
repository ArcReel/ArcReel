import { defineRegionScenarios } from "../support/scenarios.ts";
import { expect } from "../support/test.ts";

defineRegionScenarios("新建项目", [
  {
    name: "选择空白项目并填写基本信息，取消后可继续编辑草稿",
    path: "/app/studio",
    a11y: "all-viewports",
    viewports: "both",
    ready: async (page) => {
      await page.getByRole("button", { name: "新建项目" }).click();
      const dialog = page.getByRole("dialog", { name: "新建项目" });
      const title = dialog.getByRole("textbox", { name: "项目标题" });
      await expect(title).toBeFocused();
      await dialog.getByText(/^(?:空白项目)$/, { exact: true }).click();
      await title.fill("重生之皇后威武：一部关于宫廷权谋、家族兴衰与命运抗争的长篇古装剧情改编作品");
      await dialog.getByText(/^(?:旁白\/解说)$/, { exact: true }).click();
      await dialog.getByText(/^(?:分镜图生视频)$/, { exact: true }).click();
      await expect(dialog.getByRole("button", { name: "创建空白项目" })).toBeEnabled();
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "继续编辑" }).click();
      await expect(title).toHaveValue(/^重生之皇后/);
    },
  },
  {
    name: "备份导入可从同一弹窗进入",
    path: "/app/studio",
    a11y: true,
    ready: async (page) => {
      await page.getByRole("button", { name: "新建项目" }).click();
      await page.getByText(/^(?:从备份导入)$/, { exact: true }).click();
      await expect(page.getByRole("button", { name: "选择备份文件" })).toBeInViewport({ ratio: 1 });
    },
  },
]);
